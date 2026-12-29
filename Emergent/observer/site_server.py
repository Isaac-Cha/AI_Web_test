"""Private website service for probe upload, deterministic reports and requested evaluations."""

import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager, closing
from pathlib import Path
import re
import secrets
import sqlite3
from threading import Event, Lock, Thread
from time import time
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from history_inbox import HISTORY_LIMIT
from probe_releases import PROBE_SIGNATURES, current_release, download_release, version_text
from public_history import import_public_history
from report_jobs import PERIODS, ReplacedJob, calculate, claim, enqueue_report, report_job
from risk import reference_revisions
from site_admin import admin_router, curated_entries, management_key
from site_devices import ADMIN_OWNER, ACCESS_SCHEMA, UploadGrant, new_pairing, revoke, sync_info
from site_managed import publish_managed, affected_days
from site_evaluation import RUBRIC, EvaluationProviderError, evaluate, evidence, settings
from site_quote_release import quote_library_version, release_router
from site_public import account_list_fields, clean_assessment, public_entry, published_list_fields
from statistics_images import image_type
from storage import connect


PREFIX = "/api/observer"
COOKIE = "observer_session"
SESSION_AGE = 14 * 86400
AVATAR_LIMIT = 2 * 1024 * 1024
LOG = logging.getLogger(__name__)
ARTIFACTS = Path(__file__).with_name("collectors")
REFERENCE_SOURCE = "已校对的服务器参考行情"
CONTACT_FIELDS = ("email", "wechat", "qq", "phone")


def uploader_profile(row, fields=CONTACT_FIELDS):
    return {"nickname": row["nickname"] or "观摩用户",
            "contacts": {kind: row[kind] for kind in fields if row[kind]}}
ROOT = Path(os.getenv("OBSERVER_SITE_DATA", str(Path(__file__).resolve().parents[2] / "runtime" / "observer-site")))


class Credentials(BaseModel):
    phone: str = Field(default="", max_length=36)
    nickname: str = Field(default="", max_length=28)
    email: str = Field(default="", max_length=254)
    wechat: str = Field(default="", max_length=64)
    qq: str = Field(default="", max_length=32)
    password: str = Field(min_length=12, max_length=128)


class Visibility(BaseModel):
    public: bool
    label: str = Field(default="", max_length=60)
    contact_fields: list[Literal["email", "wechat", "qq", "phone"]] = Field(default_factory=list, max_length=4)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def normalized_phone(phone):
    number = re.sub(r"[\s()-]", "", phone)
    if re.fullmatch(r"1[3-9][0-9]{9}", number):
        number = "+86" + number
    return number if re.fullmatch(r"\+[1-9][0-9]{6,14}", number) else ""


def user_profile(row):
    return {"id": row["id"], "nickname": row["nickname"] or "观摩用户",
            "avatar": f"{PREFIX}/avatar?v={row['avatar_version']}" if row["avatar_version"] else None}


def open_users(root):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "website.sqlite3", timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, salt BLOB, password TEXT);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, owner INTEGER NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS devices(token TEXT PRIMARY KEY, owner INTEGER NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS auth_limits(key TEXT, window INTEGER, hits INTEGER, PRIMARY KEY(key,window));
    CREATE TABLE IF NOT EXISTS evaluation_limits(owner INTEGER, day INTEGER, hits INTEGER, PRIMARY KEY(owner,day));
    CREATE TABLE IF NOT EXISTS avatars(owner INTEGER PRIMARY KEY, mime TEXT NOT NULL,
        content BLOB NOT NULL, version TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS observer_admin_accounts(
        account_key TEXT PRIMARY KEY, label TEXT NOT NULL, visible INTEGER NOT NULL,
        archived INTEGER NOT NULL, featured INTEGER, updated_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS observer_probe_releases(
        platform TEXT NOT NULL, version INTEGER NOT NULL, sha256 TEXT NOT NULL,
        content BLOB NOT NULL, uploaded_at INTEGER NOT NULL, PRIMARY KEY(platform,version));
    CREATE TABLE IF NOT EXISTS published_strategies(owner INTEGER NOT NULL, account INTEGER NOT NULL,
        slug TEXT NOT NULL UNIQUE, label TEXT NOT NULL, preview TEXT, body TEXT, updated INTEGER NOT NULL,
        PRIMARY KEY(owner,account));
    """)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
    if "phone" not in columns:
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
            for name in ("phone", "nickname", "wechat", "qq"):
                if name not in columns:
                    db.execute(f"ALTER TABLE users ADD COLUMN {name} TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_phone ON users(phone)")
    return db


def tenant(root, owner):
    db = connect(root / f"owner-{owner}.sqlite3")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS site_probe_claims(token TEXT PRIMARY KEY,
        account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE);
    CREATE TABLE IF NOT EXISTS site_evaluations(account INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        signature TEXT, state TEXT NOT NULL, inputs TEXT NOT NULL, result TEXT,
        created INTEGER NOT NULL, PRIMARY KEY(account,signature));
    CREATE TABLE IF NOT EXISTS site_quote_revisions(account INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
        signature TEXT NOT NULL);
    """)
    db.executescript(ACCESS_SCHEMA)
    return db


class BackgroundJobs:
    def __init__(self, root):
        self.root = root
        self.stop = Event()
        self.pending = {"reports": set(), "reviews": set()}
        self.wake = {name: Event() for name in self.pending}
        self.lock = Lock()

    def schedule(self, name, owner):
        with self.lock:
            self.pending[name].add(owner)
            self.wake[name].set()

    def start(self):
        for file in self.root.glob("owner-*.sqlite3"):
            owner = file.stem.removeprefix("owner-")
            if not re.fullmatch(r"[0-9]+", owner):
                continue
            with closing(tenant(self.root, int(owner))) as db, db:
                db.execute("UPDATE report_jobs SET state='queued',phase='queued' WHERE state='running'")
                db.execute("UPDATE site_evaluations SET state='failed' WHERE state='running'")
            for kind in self.pending:
                self.schedule(kind, int(owner))
        threads = [self.start_thread(name) for name in self.pending]
        thread = Thread(target=self.refresh_quotes, daemon=True, name="observer-quotes")
        thread.start()
        threads.append(thread)
        return threads

    def refresh_quotes(self):
        while not self.stop.is_set():
            rules = quote_profile()
            try:
                version_tag = quote_library_version(self.root)
            except OSError:
                LOG.warning("Observer quote library marker could not be read")
                version_tag = ""
            if rules is not None or version_tag:
                for file in self.root.glob("owner-*.sqlite3"):
                    owner = file.stem.removeprefix("owner-")
                    # The admin tenant contains verified historic snapshots. Recalculate
                    # on probe sync, never replace them just because a server restarted.
                    if not owner.isascii() or not owner.isdigit() or int(owner) == ADMIN_OWNER:
                        continue
                    try:
                        with closing(tenant(self.root, int(owner))) as db:
                            for account in db.execute("""SELECT a.id,a.platform,a.server FROM accounts a
                                WHERE EXISTS (SELECT 1 FROM trades t WHERE t.account=a.id)""").fetchall():
                                with db:
                                    db.execute("BEGIN IMMEDIATE")
                                    account_id = account["id"]
                                    if rules is not None:
                                        apply_quote_profile(db, account_id, account["platform"], account["server"], rules)
                                    version = json.dumps([version_tag,
                                        reference_revisions(db, account_id) if rules is not None else []], ensure_ascii=False)
                                    previous = db.execute("SELECT signature FROM site_quote_revisions WHERE account=?",
                                                          (account_id,)).fetchone()
                                    if previous and previous[0] == version:
                                        continue
                                    db.execute("""INSERT INTO site_quote_revisions VALUES (?,?)
                                                  ON CONFLICT(account) DO UPDATE SET signature=excluded.signature""",
                                               (account_id, version))
                                    enqueue_report(db, account_id, recalculate=True, replace=True)
                                self.schedule("reports", int(owner))
                    except (ValueError, sqlite3.Error):
                        LOG.exception("Observer quote references could not be refreshed")
            self.stop.wait(60)

    def start_thread(self, name):
        thread = Thread(target=self.run, args=(name,), daemon=True, name=f"observer-{name}")
        thread.start()
        return thread

    def run(self, name):
        while not self.stop.is_set():
            if not self.wake[name].wait(1):
                continue
            with self.lock:
                owner = self.pending[name].pop() if self.pending[name] else None
                if not self.pending[name]:
                    self.wake[name].clear()
            if owner is None:
                continue
            try:
                with closing(tenant(self.root, owner)) as db:
                    if name == "reports":
                        job = claim(db)
                        if not job:
                            continue
                        try:
                            managed = owner == ADMIN_OWNER
                            calculate(job, db, lambda: tenant(self.root, owner),
                                      on_saved=publish_managed if managed else None,
                                      changed_days=affected_days if managed else None)
                        except ReplacedJob:
                            pass
                        except Exception:
                            LOG.exception("Observer report calculation failed")
                            with db:
                                db.execute("""UPDATE report_jobs SET state='failed',phase='failed'
                                              WHERE account=? AND generation=? AND state='running'""",
                                           (job["account"], job["generation"]))
                    elif not self.review(db):
                        continue
                self.schedule(name, owner)
            except sqlite3.Error:
                LOG.exception("Observer worker database temporarily unavailable")
                if not self.stop.wait(1):
                    self.schedule(name, owner)

    @staticmethod
    def review(db):
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT account,signature,inputs FROM site_evaluations
                                WHERE state='queued' ORDER BY created LIMIT 1""").fetchone()
            if not row:
                return False
            values = row["account"], row["signature"]
            db.execute("UPDATE site_evaluations SET state='running' WHERE account=? AND signature=?", values)
        try:
            configuration = settings()
            if not all(configuration) or row["signature"].rsplit(":", 2)[1:] != [RUBRIC, configuration[1]]:
                raise ValueError("评估配置已更新，请重新生成")
            result = evaluate(json.loads(row["inputs"]), *configuration)
        except EvaluationProviderError as error:
            LOG.warning("Observer evaluation provider rejected request (%s)", error)
            state, result = "failed", json.dumps(dict(status=error.status_code, code=error.provider_code))
        except Exception as error:
            LOG.warning("Observer evaluation failed (%s)", type(error).__name__)
            state, result = "failed", None
        else:
            state, result = "done", json.dumps(result, ensure_ascii=False)
        with db:
            db.execute("UPDATE site_evaluations SET state=?,result=? WHERE account=? AND signature=?",
                       (state, result, *values))
        return True


def report_from(db, account, period):
    if not db.execute("SELECT id FROM accounts WHERE id=?", (account,)).fetchone():
        raise HTTPException(404, "账号不存在")
    state = report_job(db, account)
    if state:
        state.pop("error", None)
    saved = db.execute("""SELECT signature,body FROM report_cache WHERE account=? AND period=?
                          AND signature LIKE 'job:%'""", (account, period)).fetchone()
    return state, saved


def quote_profile():
    profile = os.getenv("OBSERVER_QUOTE_PROFILE")
    if not profile:
        return None
    try:
        rules = json.loads(Path(profile).read_text(encoding="utf-8"))
        for rule in rules:
            filename = rule["dataset"]
            if Path(filename).name != filename or not filename.endswith(".sqlite3"):
                raise ValueError("行情库配置无效")
            for key in ("server", "platform", "symbol", "quote_symbol"):
                if not isinstance(rule[key], str) or not rule[key]:
                    raise ValueError("行情库缺少品种或服务器配置")
            int(rule["quote_account"])
            int(rule["offset_ms"])
        return rules
    except (OSError, KeyError, TypeError, ValueError):
        LOG.exception("Observer quote profile is unavailable")
        return None


def apply_quote_profile(db, account, platform, server, rules):
    symbols = set()
    for rule in rules:
        if platform != rule["platform"] or server.casefold() != rule["server"].casefold():
            continue
        symbols.add(rule["symbol"])
        db.execute("""INSERT INTO risk_quote_links(account,symbol,dataset,quote_account,quote_symbol,offset_ms,source)
                      VALUES (?,?,?,?,?,?,?)
                      ON CONFLICT(account,symbol) DO UPDATE SET dataset=excluded.dataset,
                      quote_account=excluded.quote_account,quote_symbol=excluded.quote_symbol,offset_ms=excluded.offset_ms
                      WHERE risk_quote_links.source=excluded.source AND
                            (dataset,quote_account,quote_symbol,offset_ms) !=
                            (excluded.dataset,excluded.quote_account,excluded.quote_symbol,excluded.offset_ms)""",
                   (account, rule["symbol"], rule["dataset"], int(rule["quote_account"]), rule["quote_symbol"],
                    int(rule["offset_ms"]), REFERENCE_SOURCE))
    rows = db.execute("SELECT symbol FROM risk_quote_links WHERE account=? AND source=?", (account, REFERENCE_SOURCE))
    stale = set(row[0] for row in rows) - symbols
    if stale:
        db.executemany("DELETE FROM risk_quote_links WHERE account=? AND symbol=?",
                       ((account, symbol) for symbol in stale))


def create_app(root=ROOT, origin=None, catalog_path=None, admin_token=None):
    root = Path(root)
    if admin_token is None:
        admin_token = os.getenv("ADMIN_TOKEN", "")
    catalog_path = catalog_path or os.getenv("OBSERVER_PUBLIC_CATALOG") or root / "public-catalog.json"
    origins = tuple(value.strip().rstrip("/") for value in
                    (origin or os.getenv("OBSERVER_SITE_ORIGIN", "https://www.cg-fintech.com")).split(","))
    jobs = BackgroundJobs(root)

    @asynccontextmanager
    async def lifespan(_app):
        with closing(open_users(root)):
            pass
        threads = jobs.start()
        yield
        jobs.stop.set()
        for thread in threads:
            thread.join(timeout=2)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(release_router(PREFIX, root))

    @app.middleware("http")
    async def prevent_cache(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def check_origin(request):
        if request.headers.get("origin") not in origins:
            raise HTTPException(403, "请从网站页面提交请求")

    def authenticated(request):
        key = request.cookies.get(COOKIE, "")
        with closing(open_users(root)) as db:
            row = db.execute("""SELECT u.id,u.nickname,u.email,u.wechat,u.qq,u.phone,a.version AS avatar_version
                                FROM sessions s JOIN users u ON s.owner=u.id LEFT JOIN avatars a ON a.owner=u.id
                                WHERE s.token=? AND s.expires>? AND u.id>0""", (digest(key), int(time()))).fetchone()
        if not row:
            raise HTTPException(401, "请先登录")
        return dict(row)

    @app.get(PREFIX + "/session")
    def session(request: Request):
        return user_profile(authenticated(request))

    @app.get(PREFIX + "/health")
    def health():
        return {"ok": True}

    @app.post(PREFIX + "/session")
    def login(data: Credentials, request: Request, response: Response, register: bool = False):
        check_origin(request)
        email = data.email.strip().casefold()
        phone = normalized_phone(data.phone)
        fullname = data.nickname.strip()
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise HTTPException(400, "请输入有效邮箱")
        if (register and (not phone or not fullname or not fullname.isprintable())) or (not phone and not email):
            raise HTTPException(400, "请输入有效手机号" + ("和昵称" if register else ""))
        identifier = phone or email
        now = int(time())
        peer = request.client.host if request.client else "unknown"
        with closing(open_users(root)) as db:
            with db:
                db.execute("DELETE FROM auth_limits WHERE window<?", (now // 900 - 1,))
                hits = db.execute("""INSERT INTO auth_limits VALUES (?,?,1)
                    ON CONFLICT(key,window) DO UPDATE SET hits=hits+1 RETURNING hits""",
                    (digest(peer + (":register" if register else ":" + identifier)), now // 900)).fetchone()[0]
            if hits > (20 if register else 12):
                raise HTTPException(429, "请求过多，请稍后重试")
            if register:
                salt = secrets.token_bytes(16)
                try:
                    with db:
                        owner = db.execute("""INSERT INTO users(email,salt,password,phone,nickname,wechat,qq)
                                              VALUES (?,?,?,?,?,?,?) RETURNING id""",
                                           (email or None, salt, password_hash(data.password, salt), phone, fullname,
                                            data.wechat.strip() or None, data.qq.strip() or None)).fetchone()[0]
                except sqlite3.IntegrityError as error:
                    raise HTTPException(409, "手机号或邮箱已有账号，请登录") from error
            else:
                row = db.execute("SELECT * FROM users WHERE phone=?" if phone else "SELECT * FROM users WHERE email=?",
                                 (identifier,)).fetchone()
                value = password_hash(data.password, row["salt"] if row else bytes(16))
                if not row or not secrets.compare_digest(value, row["password"]):
                    raise HTTPException(401, "账号或密码不匹配")
                owner = row["id"]
            key = secrets.token_urlsafe(32)
            with db:
                db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
                db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(key), owner, now + SESSION_AGE))
                profile = db.execute("""SELECT u.id,u.nickname,a.version AS avatar_version FROM users u
                                         LEFT JOIN avatars a ON a.owner=u.id WHERE u.id=?""", (owner,)).fetchone()
        response.set_cookie(COOKIE, key, max_age=SESSION_AGE, httponly=True, secure=origins[0].startswith("https://"),
                            samesite="strict", path=PREFIX)
        return user_profile(profile)

    @app.delete(PREFIX + "/session")
    def logout(request: Request, response: Response):
        check_origin(request)
        with closing(open_users(root)) as db, db:
            db.execute("DELETE FROM sessions WHERE token=?", (digest(request.cookies.get(COOKIE, "")),))
        response.delete_cookie(COOKIE, path=PREFIX)
        return {"ok": True}

    @app.get(PREFIX + "/avatar")
    def avatar(request: Request):
        owner = authenticated(request)["id"]
        with closing(open_users(root)) as db:
            record = db.execute("SELECT mime,content FROM avatars WHERE owner=?", (owner,)).fetchone()
        if not record:
            raise HTTPException(404, "暂无头像")
        return Response(record["content"], media_type=record["mime"])

    @app.put(PREFIX + "/avatar")
    async def upload_avatar(request: Request):
        check_origin(request)
        owner = authenticated(request)["id"]
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > AVATAR_LIMIT:
                raise HTTPException(413, "头像不能超过 2 MiB")
            content.extend(chunk)
        try:
            mime = image_type(content)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        version = hashlib.sha256(content).hexdigest()[:16]
        with closing(open_users(root)) as db, db:
            db.execute("""INSERT INTO avatars VALUES (?,?,?,?) ON CONFLICT(owner) DO UPDATE SET
                          mime=excluded.mime,content=excluded.content,version=excluded.version""",
                       (owner, mime, bytes(content), version))
        return {"avatar": f"{PREFIX}/avatar?v={version}"}

    @app.get(PREFIX + "/public/accounts")
    def public_accounts():
        with closing(open_users(root)) as db:
            curated = [published_list_fields(entry) for entry in curated_entries(catalog_path, db)]
            shared = [published_list_fields(json.loads(row["legacy_body"])) if row["legacy_body"] else json.loads(row["preview"])
                      for row in db.execute("""SELECT p.preview,
                                                CASE WHEN json_type(p.preview,'$.style') IS NULL THEN p.body END legacy_body
                                              FROM published_strategies p LEFT JOIN observer_admin_accounts m
                                                ON m.account_key='customer-'||p.owner||'-'||p.account
                                              WHERE p.preview IS NOT NULL AND COALESCE(m.visible,1)=1 AND COALESCE(m.archived,0)=0
                                              ORDER BY p.updated DESC,p.slug""")]
        return curated + shared

    @app.get(PREFIX + "/public/strategies")
    def public_strategies():
        with closing(open_users(root)) as db:
            curated = [dict(published_list_fields(entry), thesis=(entry.get("review") or {}).get("thesis", ""))
                       for entry in curated_entries(catalog_path, db) if entry["ea_strategy"]]
            shared = []
            for row in db.execute("""SELECT p.body FROM published_strategies p
                                     LEFT JOIN observer_admin_accounts m
                                       ON m.account_key='customer-'||p.owner||'-'||p.account
                                     WHERE p.body IS NOT NULL
                                       AND COALESCE(m.visible,1)=1 AND COALESCE(m.archived,0)=0
                                     ORDER BY p.updated DESC""",):
                entry = json.loads(row["body"])
                if not entry.get("review"):
                    continue
                shared.append(dict(published_list_fields(entry),
                                   thesis=(entry.get("review") or {}).get("thesis", "")))
        return curated + shared

    @app.get(PREFIX + "/public/accounts/{account}/report")
    def public_report(account: str, period: str = "day"):
        if period not in PERIODS:
            raise HTTPException(400, "统计周期无效")
        if account.startswith("public-"):
            with closing(open_users(root)) as db:
                for entry in curated_entries(catalog_path, db):
                    if entry["account"]["id"] == account:
                        return {"report": entry["reports"][period], "review": entry["review"]}
        if re.fullmatch(r"shared-[A-Za-z0-9_-]{22}", account):
            with closing(open_users(root)) as db:
                row = db.execute("""SELECT p.body,u.nickname FROM published_strategies p
                                   JOIN users u ON p.owner=u.id
                                   LEFT JOIN observer_admin_accounts m ON m.account_key='customer-'||p.owner||'-'||p.account
                                   WHERE p.slug=? AND p.body IS NOT NULL
                                     AND COALESCE(m.visible,1)=1 AND COALESCE(m.archived,0)=0""", (account,)).fetchone()
            if row:
                entry = json.loads(row["body"])
                uploader = entry.get("uploader") or {"nickname": row["nickname"] or "观摩用户", "contacts": {}}
                return {"report": entry["reports"][period], "review": entry["review"], "uploader": uploader}
        raise HTTPException(404, "暂无公开账号")

    @app.get(PREFIX + "/probe/versions")
    def probe_versions():
        with closing(open_users(root)) as db:
            releases = {name: current_release(db, ARTIFACTS, name) for name in PROBE_SIGNATURES}
        return {name: {"version": version_text(release["version"]), "available": release["available"]}
                for name, release in releases.items()}

    @app.get(PREFIX + "/probe/{platform}/version", response_class=PlainTextResponse)
    def probe_current_version(platform: str):
        with closing(open_users(root)) as db:
            release = current_release(db, ARTIFACTS, platform)
        if not release["available"]:
            raise HTTPException(503, "探针编译包暂不可用")
        return str(release["version"])

    @app.get(PREFIX + "/probe/{platform}")
    def probe(platform: str):
        with closing(open_users(root)) as db:
            return download_release(db, ARTIFACTS, platform)

    def issue(owner, account=None):
        return new_pairing(lambda: open_users(root), lambda i: tenant(root, i),
                           origins[0] + PREFIX + "/ingest", owner, account)

    @app.post(PREFIX + "/pairing")
    def pairing(request: Request):
        check_origin(request)
        return issue(authenticated(request)["id"])

    @app.post(PREFIX + "/accounts/{account}/pairing")
    def rebind(account: int, request: Request):
        check_origin(request)
        return issue(authenticated(request)["id"], account)

    @app.post(PREFIX + "/accounts/{account}/revoke")
    def revoke_probes(account: int, request: Request):
        check_origin(request)
        owner = authenticated(request)["id"]
        with closing(tenant(root, owner)) as db:
            return revoke(db, account)

    def accept(owner, token, expires, content, remember):
        grant = UploadGrant(owner, token, expires, remember)

        def resolve(db, identity, account_type, action):
            account = grant.resolve(db, identity, account_type, action)
            if (rules := quote_profile()) is not None:
                apply_quote_profile(db, account, identity[0], identity[1], rules)
            return account

        try:
            with closing(tenant(root, owner)) as db:
                counts = import_public_history(db, None, content, resolve_account=resolve)
        except (ValueError, sqlite3.IntegrityError) as error:
            raise HTTPException(422, str(error)) from error
        jobs.schedule("reports", owner)
        return {"accepted": True, "imported": counts, **grant.receipt(lambda: open_users(root))}

    @app.post(PREFIX + "/ingest")
    async def ingest(request: Request):
        bearer = request.headers.get("authorization", "")
        if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{32}", bearer):
            raise HTTPException(401, "缺少探针绑定码")
        token = digest(bearer[7:])
        with closing(open_users(root)) as db:
            device = db.execute("SELECT owner,expires FROM devices WHERE token=?", (token,)).fetchone()
        if not device:
            raise HTTPException(401, "绑定码无效")
        buffer = bytearray()
        async for chunk in request.stream():
            if len(buffer) + len(chunk) > HISTORY_LIMIT:
                raise HTTPException(413, "历史包超过单次上传限制")
            buffer.extend(chunk)
        return await run_in_threadpool(accept, device["owner"], token, device["expires"], bytes(buffer),
                                       request.headers.get("x-observer-remember") == "1")

    def tenant_summaries(db):
        result = []
        for row in db.execute("SELECT id,platform,server,login,label,currency,account_type FROM accounts ORDER BY id DESC"):
            item = dict(row)
            state, saved = report_from(db, row["id"], "day")
            item["state"] = state["state"] if state else None
            if saved:
                body = json.loads(saved["body"])
                item["profit_curve_thumbnail"] = body.get("profit_curve_thumbnail")
                review = db.execute("""SELECT result FROM site_evaluations
                                       WHERE account=? AND signature=? AND state='done'""",
                                    (row["id"], signature(saved))).fetchone()
                assessment = json.loads(review[0]) if review else None
                item.update(account_list_fields(item, body, assessment))
                item["score"] = assessment.get("score") if assessment else None
            result.append(item)
        return result

    @app.get(PREFIX + "/accounts")
    def accounts(request: Request):
        owner = authenticated(request)["id"]
        with closing(tenant(root, owner)) as db:
            return tenant_summaries(db)

    def publication_blocked(db, owner, account):
        rule = db.execute("SELECT visible,archived FROM observer_admin_accounts WHERE account_key=?",
                          (management_key(owner, account),)).fetchone()
        return bool(rule and (not rule["visible"] or rule["archived"]))

    @app.get(PREFIX + "/accounts/{account}/report")
    def account_report(account: int, request: Request, period: str = "day"):
        user = authenticated(request)
        owner = user["id"]
        if period not in PERIODS:
            raise HTTPException(400, "统计周期无效")
        with closing(tenant(root, owner)) as db:
            state, saved = report_from(db, account, period)
            sync = sync_info(db, account)
        with closing(open_users(root)) as db:
            row = db.execute("SELECT slug,label,preview,body,updated FROM published_strategies WHERE owner=? AND account=?",
                             (owner, account)).fetchone()
            blocked = publication_blocked(db, owner, account)
        visibility = {"public": bool(row and row["preview"]), "id": row["slug"] if row else None,
                      "label": row["label"] if row else "", "updated": row["updated"] if row else None,
                      "moderated": blocked}
        published = json.loads(row["body"]) if row and row["body"] else {}
        visibility["contact_fields"] = list(published.get("uploader", {}).get("contacts", {}))
        return {"calculation": state, "report": json.loads(saved["body"]) if saved else None,
                "visibility": visibility, "uploader": uploader_profile(user), "sync": sync}

    @app.post(PREFIX + "/accounts/{account}/recalculate", status_code=202)
    def recalculate(account: int, request: Request):
        check_origin(request)
        owner = authenticated(request)["id"]
        with closing(tenant(root, owner)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM accounts WHERE id=?", (account,)).fetchone():
                raise HTTPException(404, "账号不存在")
            if not db.execute("SELECT 1 FROM trades WHERE account=? LIMIT 1", (account,)).fetchone():
                raise HTTPException(409, "请先上传历史订单")
            job = enqueue_report(db, account)
        jobs.schedule("reports", owner)
        return {"calculation": job}

    @app.put(PREFIX + "/accounts/{account}/visibility")
    def set_visibility(account: int, change: Visibility, request: Request):
        check_origin(request)
        user = authenticated(request)
        owner = user["id"]
        with closing(tenant(root, owner)) as db, db:
            db.execute("BEGIN")
            state, saved = report_from(db, account, "day")
            if change.public:
                if not saved or not state or state["state"] != "done" or saved["signature"] != f"job:{state['generation']}":
                    raise HTTPException(409, "请等待统计完成后再公开")
                raw = db.execute("SELECT platform,server,login,currency,account_type FROM accounts WHERE id=?", (account,)).fetchone()
                reports = {row["period"]: json.loads(row["body"]) for row in db.execute(
                    "SELECT period,body FROM report_cache WHERE account=? AND signature=?", (account, saved["signature"])
                )}
                if not all(period in reports for period in PERIODS):
                    raise HTTPException(409, "统计报告还未完整生成")
                existing_review = db.execute("""SELECT result FROM site_evaluations WHERE account=? AND signature=?
                                               AND state='done'""", (account, signature(saved))).fetchone()
                private_review = clean_assessment(json.loads(existing_review[0]), [raw["login"]]) if existing_review else None
                label = change.label.strip() or raw["platform"] + " 观摩策略"
                login_in_label = re.search(r"(?<!\d)" + re.escape(raw["login"]) + r"(?!\d)", label)
                if not label.isprintable() or login_in_label or re.search(r"https?://", label, re.I):
                    raise HTTPException(422, "请填写策略名称，避免使用交易账号或链接")
        updated = int(time())
        with closing(open_users(root)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT slug,label FROM published_strategies WHERE owner=? AND account=?", (owner, account)).fetchone()
            slug = row["slug"] if row else None
            if not change.public:
                db.execute("UPDATE published_strategies SET preview=NULL,body=NULL,updated=? WHERE owner=? AND account=?",
                           (updated, owner, account))
                return {"public": False, "id": slug, "label": row["label"] if row else "", "updated": updated,
                        "moderated": publication_blocked(db, owner, account)}
            slug = slug or "shared-" + secrets.token_urlsafe(16)
            metadata = {key: raw[key] for key in ("platform", "currency", "account_type")}
            entry = public_entry(dict(metadata, id=slug, label=label), reports, private_review)
            entry["uploader"] = uploader_profile(user, change.contact_fields)
            db.execute("""INSERT INTO published_strategies VALUES (?,?,?,?,?,?,?)
                          ON CONFLICT(owner,account) DO UPDATE SET label=excluded.label,preview=excluded.preview,
                          body=excluded.body,updated=excluded.updated""",
                       (owner, account, slug, label, json.dumps(entry["account"], ensure_ascii=False),
                        json.dumps(entry, ensure_ascii=False, allow_nan=False), updated))
            blocked = publication_blocked(db, owner, account)
        return {"public": True, "id": slug, "label": label, "updated": updated, "moderated": blocked,
                "contact_fields": list(entry["uploader"]["contacts"])}

    def signature(saved):
        return ":".join((saved["signature"], RUBRIC, settings()[1]))

    def reserve_review(owner):
        day = int(time()) // 86400
        with closing(open_users(root)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous, total = db.execute("""SELECT COALESCE(SUM(CASE WHEN owner=? THEN hits ELSE 0 END),0),
                                            COALESCE(SUM(hits),0) FROM evaluation_limits WHERE day=?""",
                                         (owner, day)).fetchone()
            if previous >= int(os.getenv("OBSERVER_DAILY_REVIEWS_PER_USER", "5")) or total >= int(
                os.getenv("OBSERVER_DAILY_REVIEWS_TOTAL", "100")
            ):
                raise HTTPException(429, "今日评估额度已用完")
            db.execute("DELETE FROM evaluation_limits WHERE day<?", (day - 7,))
            db.execute("""INSERT INTO evaluation_limits VALUES (?,?,1)
                          ON CONFLICT(owner,day) DO UPDATE SET hits=hits+1""", (owner, day))

    @app.get(PREFIX + "/accounts/{account}/evaluation")
    def evaluation(account: int, request: Request):
        owner = authenticated(request)["id"]
        with closing(tenant(root, owner)) as db:
            _, saved = report_from(db, account, "day")
            if not saved:
                return {"state": None}
            current = signature(saved)
            row = db.execute("""SELECT signature,state,result FROM site_evaluations WHERE account=?
                                ORDER BY (signature=?) DESC, created DESC LIMIT 1""", (account, current)).fetchone()
            if not row:
                return {"state": None}
            result = json.loads(row["result"]) if row["result"] else None
            failed = row["state"] == "failed"
            return {"state": row["state"], "stale": row["signature"] != current,
                    "result": None if failed else result, "provider_error": result if failed else None}

    @app.post(PREFIX + "/accounts/{account}/evaluation")
    def request_evaluation(account: int, request: Request):
        check_origin(request)
        owner = authenticated(request)["id"]
        with closing(tenant(root, owner)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state, saved = report_from(db, account, "day")
            if not saved or not state or state["state"] != "done" or saved["signature"] != f"job:{state['generation']}":
                raise HTTPException(409, "请等待当前统计完成")
            current = signature(saved)
            previous = db.execute("SELECT state FROM site_evaluations WHERE account=? AND signature=?",
                                  (account, current)).fetchone()
            if previous and previous["state"] != "failed":
                return {"state": previous["state"]}
            if not all(settings()):
                raise HTTPException(503, "策略评估服务尚未配置")
            try:
                inputs = evidence(json.loads(saved["body"]))
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            reserve_review(owner)
            db.execute("""INSERT INTO site_evaluations VALUES (?,?,'queued',?,NULL,?)
                          ON CONFLICT(account,signature) DO UPDATE SET state='queued',result=NULL,created=excluded.created""",
                       (account, current, json.dumps(inputs, ensure_ascii=False), int(time())))
        jobs.schedule("reviews", owner)
        return {"state": "queued"}

    app.include_router(admin_router(
        PREFIX, admin_token.strip().encode(), root, catalog_path, ARTIFACTS,
        users_db=lambda: open_users(root), tenant_db=lambda owner: tenant(root, owner),
        tenant_summaries=tenant_summaries, report_from=report_from, report_signature=signature,
        uploader_profile=uploader_profile, check_origin=check_origin, issue=issue,
    ))
    return app


app = create_app()
