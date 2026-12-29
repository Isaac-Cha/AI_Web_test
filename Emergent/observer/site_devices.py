"""Account-scoped upload grants. The routing database and tenant store only digests."""
from contextlib import closing
import hashlib
import re
import secrets
from time import time

from fastapi import HTTPException

from storage import find_matching_account, server_key, upsert_account


PAIRING_AGE = 20 * 60
ADMIN_OWNER = 0  # Website admin authentication only. Website registrations start at 1.
ACCESS_SCHEMA = """
CREATE TABLE IF NOT EXISTS site_device_access(
    token TEXT PRIMARY KEY, account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('pair','device')), parent TEXT,
    last_sync INTEGER, exchanged INTEGER, revoked INTEGER);
CREATE INDEX IF NOT EXISTS device_scope ON site_device_access(account);
"""


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def new_pairing(users_db, tenant_db, endpoint, owner, account=None):
    raw = secrets.token_urlsafe(24)
    key = token_hash(raw)
    if account is not None:
        with closing(tenant_db(owner)) as db, db:
            if not db.execute("SELECT 1 FROM accounts WHERE id=?", (account,)).fetchone():
                raise HTTPException(404, "账号不存在")
            db.execute("INSERT INTO site_device_access(token,account,kind) VALUES (?,?,'pair')", (key, account))
    elif owner == ADMIN_OWNER:
        raise HTTPException(403, "管理员请从原账号生成绑定码")
    with closing(users_db()) as db, db:
        db.execute("INSERT INTO devices VALUES (?,?,?)", (key, owner, int(time()) + PAIRING_AGE))
    return {"code": raw, "expires_in": PAIRING_AGE, "endpoint": endpoint}


def sync_info(db, account):
    row = db.execute("""SELECT COUNT(*) FROM site_probe_claims c
                        LEFT JOIN site_device_access a ON a.token=c.token
                        WHERE c.account=? AND a.revoked IS NULL AND a.exchanged IS NULL""", (account,)).fetchone()
    last = db.execute("SELECT MAX(last_sync) FROM site_device_access WHERE account=?", (account,)).fetchone()[0]
    return dict(ready=True, device_count=row[0], last_sync=last, last_published=None, warning=None)


def revoke(db, account):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM accounts WHERE id=?", (account,)).fetchone():
            raise HTTPException(404, "账号不存在")
        # Import pre-1.13 grants before invalidating them, including any in-flight initial request.
        db.execute("""INSERT OR IGNORE INTO site_device_access(token,account,kind)
                      SELECT token,account,'pair' FROM site_probe_claims WHERE account=?""", (account,))
        count = sync_info(db, account)["device_count"]
        db.execute("UPDATE site_device_access SET revoked=? WHERE account=? AND revoked IS NULL",
                   (int(time()), account))
    return {"revoked": count}


class UploadGrant:
    def __init__(self, owner, key, expires, remember):
        self.owner = owner
        self.key = key
        self.expires = expires
        self.remember = remember
        self.device = None
        self.account = None

    def resolve(self, db, identity, account_type, action):
        # Called inside the same BEGIN IMMEDIATE as the history merge. A failed upload
        # cannot consume a pairing code, advance last_sync or bind the wrong account.
        now = int(time())
        access = db.execute("SELECT * FROM site_device_access WHERE token=?", (self.key,)).fetchone()
        bound = db.execute("SELECT account FROM site_probe_claims WHERE token=?", (self.key,)).fetchone()
        if access and access["revoked"] is not None:
            raise HTTPException(401, "探针授权已撤销，请重新绑定")
        if access and access["exchanged"] is not None:
            if not self.remember or now >= access["exchanged"] + PAIRING_AGE:
                raise HTTPException(401, "绑定码已换取设备授权，请重新绑定")
        if not bound and (self.expires <= now or action != "initial"):
            raise ValueError("绑定码已失效，或探针需要首次同步")
        platform, server, login, currency = identity
        if not re.fullmatch(r"[0-9]{1,20}", login) or len(server) > 128 or not re.fullmatch(r"[A-Z0-9]{2,8}", currency):
            raise ValueError("探针包的账号标识无效")
        account = bound["account"] if bound else access["account"] if access else None
        if account is None:
            if self.owner == ADMIN_OWNER:
                raise HTTPException(403, "请为该管理员账号单独绑定")
            existing = find_matching_account(db, platform, server, login)
            account = existing["id"] if existing else upsert_account(
                db, dict(platform=platform, server=server, login=login, currency=currency, account_type=account_type))
        else:
            row = db.execute("SELECT platform,server,login FROM accounts WHERE id=?", (account,)).fetchone()
            if not row or (row[0],server_key(row[1]),row[2]) != (platform,server_key(server),login):
                raise ValueError("该授权与当前平台、服务器或交易账号不匹配，请切回原账号或单独绑定")
        self.account = account
        if not bound:
            db.execute("INSERT INTO site_probe_claims VALUES (?,?)", (self.key, account))
        if not access:
            db.execute("INSERT INTO site_device_access(token,account,kind) VALUES (?,?,'pair')", (self.key, account))
        db.execute("UPDATE site_device_access SET last_sync=? WHERE token=?", (now, self.key))
        if access and access["kind"] == "device":
            # Close the code's lost-response retry window after the first device upload.
            db.execute("UPDATE site_device_access SET revoked=? WHERE token=? AND revoked IS NULL",
                       (now, access["parent"]))
        elif self.remember:
            self.device = secrets.token_urlsafe(24)
            child = token_hash(self.device)
            db.execute("UPDATE site_device_access SET exchanged=COALESCE(exchanged,?) WHERE token=?", (now, self.key))
            db.execute("UPDATE site_device_access SET revoked=? WHERE parent=? AND revoked IS NULL", (now, self.key))
            db.execute("""INSERT INTO site_device_access(token,account,kind,parent,last_sync)
                          VALUES (?,?,'device',?,?)""", (child, account, self.key, now))
            db.execute("INSERT INTO site_probe_claims VALUES (?,?)", (child, account))
        return account

    def receipt(self, users_db):
        if not self.device:
            return {}
        with closing(users_db()) as db, db:
            # A device token without an existing bound claim can never perform a first sync.
            db.execute("INSERT INTO devices VALUES (?,?,0)", (token_hash(self.device), self.owner))
        return {"device_token": self.device}
