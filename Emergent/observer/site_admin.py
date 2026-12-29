"""Website admin routes for the observer service."""

from contextlib import closing
import json
import re
import secrets
from time import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from probe_releases import MAX_PROBE_BYTES, PROBE_SIGNATURES, current_release, upload_release, version_text
from report_jobs import PERIODS
from site_public import published_list_fields
from site_devices import ADMIN_OWNER, revoke
from site_managed import admin_file, managed_catalog, managed_id, private_detail


class AccountManagement(BaseModel):
    label: str = Field(default="", max_length=60)
    visible: bool
    featured: bool = False
    archived: bool = False


def management_key(owner, account):
    return f"customer-{owner}-{account}"


def management_state(entry, rule=None):
    return {"label": rule["label"] if rule else "",
            "visible": bool(rule["visible"]) if rule else True,
            "archived": bool(rule["archived"]) if rule else False,
            "featured": bool(rule["featured"]) if rule and rule["featured"] is not None
            else bool(entry.get("ea_strategy"))}


def curated_entries(catalog_path, db, *, include_hidden=False):
    rules = {row["account_key"]: row for row in db.execute(
        "SELECT * FROM observer_admin_accounts WHERE account_key LIKE 'public-%'")}
    for entry in managed_catalog(db, catalog_path):
        rule = management_state(entry, rules.get(entry["account"]["id"]))
        if not include_hidden and (not rule["visible"] or rule["archived"]):
            continue
        if rule["label"]:
            account = {**entry["account"], "label": rule["label"]}
            entry = {**entry, "account": account, "reports": {
                period: {**report, "account": {**report["account"], "label": rule["label"]}}
                for period, report in entry["reports"].items()
            }}
        yield {**entry, "ea_strategy": rule["featured"], "management": rule}


def admin_router(prefix, admin_token, root, catalog_path, artifacts, *,
                 users_db, tenant_db, tenant_summaries, report_from, report_signature, uploader_profile, check_origin, issue):
    def require_admin(request: Request):
        if not admin_token:
            raise HTTPException(503, "观摩后台尚未配置管理员凭据")
        supplied = request.headers.get("x-admin-token", "").strip().encode()
        if not secrets.compare_digest(supplied, admin_token):
            raise HTTPException(401, "请使用网站管理员身份登录")

    router = APIRouter(prefix=prefix + "/admin", dependencies=[Depends(require_admin)])

    def tenant_owner(db, key):
        match = re.fullmatch(r"customer-([1-9]\d{0,17})-([1-9]\d{0,17})", key)
        if not match:
            raise HTTPException(404, "账号不存在")
        owner, number = map(int, match.groups())
        row = db.execute("SELECT nickname,email,wechat,qq,phone FROM users WHERE id=?", (owner,)).fetchone()
        if not row or not (root / f"owner-{owner}.sqlite3").is_file():
            raise HTTPException(404, "账号不存在")
        return owner, number, row

    def customer_status(db, key, owner, account):
        rule = db.execute("SELECT * FROM observer_admin_accounts WHERE account_key=?", (key,)).fetchone()
        publication = db.execute("""SELECT slug FROM published_strategies
                                    WHERE owner=? AND account=? AND body IS NOT NULL""", (owner, account)).fetchone()
        return management_state({}, rule), bool(publication)

    @router.get("/accounts")
    def accounts():
        with closing(users_db()) as db:
            items = [{**published_list_fields(entry), "kind": "curated", "management": entry["management"],
                      "owner_published": True}
                     for entry in curated_entries(catalog_path, db, include_hidden=True)]
            rules = {row["account_key"]: row for row in db.execute(
                "SELECT * FROM observer_admin_accounts WHERE account_key LIKE 'customer-%'")}
            published = {(row["owner"], row["account"]) for row in db.execute(
                "SELECT owner,account FROM published_strategies WHERE body IS NOT NULL")}
            owners = db.execute("SELECT id,nickname FROM users ORDER BY id").fetchall()
        if admin_file(root).is_file():
            with closing(tenant_db(ADMIN_OWNER)) as managed:
                identities = {r["slug"]: dict(login=r["login"], server=r["server"]) for r in managed.execute(
                    "SELECT p.slug,a.login,a.server FROM admin_publications p JOIN accounts a ON a.id=p.account")}
            for item in items:
                item.update(identities.get(item["id"], {}))
        for user in owners:
            owner = user["id"]
            if not (root / f"owner-{owner}.sqlite3").is_file():
                continue
            with closing(tenant_db(owner)) as tenant:
                for item in tenant_summaries(tenant):
                    key = management_key(owner, item["id"])
                    rule = management_state({}, rules.get(key))
                    items.append({**item, "id": key, "kind": "customer",
                                  "label": rule["label"] or item["label"],
                                  "uploader": {"nickname": user["nickname"] or "观摩用户"},
                                  "management": rule, "owner_published": (owner, item["id"]) in published})
        return items

    @router.get("/accounts/{key}/report")
    def report(key: str, period: str = "day"):
        if period not in PERIODS:
            raise HTTPException(400, "统计周期无效")
        with closing(users_db()) as db:
            if key.startswith("public-"):
                for entry in curated_entries(catalog_path, db, include_hidden=True):
                    if entry["account"]["id"] == key:
                        private, detail = private_detail(root, tenant_db, key, report_from, period)
                        return {"id": key, "kind": "curated", "account": {**entry["account"], **private}, **detail,
                                "report": entry["reports"][period], "review": entry["review"],
                                "management": entry["management"], "owner_published": True}
                raise HTTPException(404, "账号不存在")
            owner, account, user = tenant_owner(db, key)
            rule, published = customer_status(db, key, owner, account)
        with closing(tenant_db(owner)) as db:
            state, saved = report_from(db, account, period)
            row = db.execute("SELECT id,login,label,platform,server,currency,account_type FROM accounts WHERE id=?",
                             (account,)).fetchone()
            review = db.execute("""SELECT result FROM site_evaluations
                                   WHERE account=? AND signature=? AND state='done'""",
                                (account, report_signature(saved))).fetchone() if saved else None
        return {"id": key, "kind": "customer", "account": dict(row),
                "report": json.loads(saved["body"]) if saved else None,
                "review": json.loads(review["result"]) if review else None, "calculation": state,
                "management": rule, "owner_published": published, "uploader": uploader_profile(user)}

    @router.put("/accounts/{key}")
    def update_account(key: str, change: AccountManagement, request: Request):
        check_origin(request)
        label = change.label.strip()
        if label and (not label.isprintable() or re.search(r"https?://", label, re.I)):
            raise HTTPException(422, "请填写有效的策略名称")
        with closing(users_db()) as db:
            curated = key.startswith("public-")
            if curated:
                if not any(entry["account"]["id"] == key for entry in managed_catalog(db, catalog_path)):
                    raise HTTPException(404, "账号不存在")
            else:
                owner, account, _ = tenant_owner(db, key)
                with closing(tenant_db(owner)) as tenant:
                    report_from(tenant, account, "day")
            with db:
                db.execute("""INSERT INTO observer_admin_accounts VALUES (?,?,?,?,?,?)
                              ON CONFLICT(account_key) DO UPDATE SET label=excluded.label,visible=excluded.visible,
                              archived=excluded.archived,featured=excluded.featured,updated_at=excluded.updated_at""",
                           (key, label, int(change.visible), int(change.archived),
                            int(change.featured) if curated else None, int(time())))
        return {"saved": True}

    def original_account(key):
        if not admin_file(root).is_file():
            raise HTTPException(409, "请先迁移原始观摩记录")
        with closing(tenant_db(ADMIN_OWNER)) as db:
            return managed_id(db, key)

    @router.post("/accounts/{key}/pairing")
    def pair_account(key: str, request: Request):
        check_origin(request)
        return issue(ADMIN_OWNER, original_account(key))

    @router.post("/accounts/{key}/revoke")
    def revoke_account(key: str, request: Request):
        check_origin(request)
        account = original_account(key)
        with closing(tenant_db(ADMIN_OWNER)) as db:
            return revoke(db, account)

    @router.get("/probes")
    def probe_list():
        with closing(users_db()) as db:
            result = {}
            for platform in PROBE_SIGNATURES:
                release = current_release(db, artifacts, platform)
                history = db.execute("""SELECT version,sha256,length(content) AS size,uploaded_at
                                        FROM observer_probe_releases WHERE platform=? ORDER BY version DESC LIMIT 10""",
                                     (platform,)).fetchall()
                result[platform] = {**release, "version": version_text(release["version"]),
                                    "history": [{**dict(row), "version": version_text(row["version"])} for row in history]}
        return result

    @router.post("/probes/{platform}")
    async def publish_probe(platform: str, version: str, request: Request):
        check_origin(request)
        if platform not in PROBE_SIGNATURES:
            raise HTTPException(404, "不支持的探针平台")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_PROBE_BYTES:
                raise HTTPException(413, "探针编译包不能超过 8 MB")
            data.extend(chunk)

        def save():
            with closing(users_db()) as db:
                release = upload_release(db, artifacts, platform, version, bytes(data))
            return {**release, "version": version_text(release["version"])}

        return await run_in_threadpool(save)

    return router
