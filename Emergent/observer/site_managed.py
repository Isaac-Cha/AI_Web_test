"""Admin-only tenant for legacy website reports. Public views read sanitized snapshots only."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from time import time

from fastapi import HTTPException

from site_devices import ADMIN_OWNER, sync_info
from site_public import PERIODS, pick, public_catalog, public_entry
from storage import DAY


def admin_file(root):
    return Path(root) / f"owner-{ADMIN_OWNER}.sqlite3"


def seed_admin(db, catalog_path):
    """One-time offline operation on an explicitly selected, private staging database."""
    entries = public_catalog(catalog_path)
    ids = {r[0] for r in db.execute("SELECT id FROM accounts")}
    if not entries or len(entries) != len(ids):
        raise ValueError("公开目录和待迁移的账号数不符")
    db.executescript("""
        CREATE TABLE admin_publications(
            account INTEGER PRIMARY KEY REFERENCES accounts(id), slug TEXT UNIQUE NOT NULL,
            ordinal INTEGER UNIQUE NOT NULL, body TEXT NOT NULL, updated INTEGER, generation INTEGER DEFAULT 0);
        CREATE TABLE admin_changed_intervals(
            account INTEGER NOT NULL, first INTEGER NOT NULL, last INTEGER NOT NULL,
            PRIMARY KEY(account,first,last)) WITHOUT ROWID;
        CREATE TRIGGER admin_new_trade AFTER INSERT ON trades BEGIN
            INSERT OR IGNORE INTO admin_changed_intervals VALUES
                (new.account,new.opened/86400000,COALESCE(new.closed,new.opened)/86400000);
        END;
        CREATE TRIGGER admin_trade_correction AFTER UPDATE ON trades
        WHEN (old.opened,old.closed,old.lots,old.side,old.symbol,old.entry,old.exit,old.profit,old.contract,old.conversion)
             IS NOT (new.opened,new.closed,new.lots,new.side,new.symbol,new.entry,new.exit,new.profit,new.contract,new.conversion)
        BEGIN
            INSERT OR IGNORE INTO admin_changed_intervals VALUES
                (new.account,min(old.opened,new.opened)/86400000,
                 max(COALESCE(old.closed,old.opened),COALESCE(new.closed,new.opened))/86400000);
        END;
    """)
    with db:
        for pos, entry in enumerate(entries):
            meta = entry["account"]
            number = int(meta["id"].removeprefix("public-"))
            row = db.execute("SELECT label,platform,currency FROM accounts WHERE id=?", (number,)).fetchone()
            if number not in ids or not row or tuple(row) != tuple(meta[k] for k in ("label","platform","currency")):
                raise ValueError("公开目录与交易账号不符")
            closed = db.execute("SELECT count(*) FROM trades WHERE account=? AND closed IS NOT NULL", (number,)).fetchone()[0]
            if not closed or not all(entry["reports"][p]["summary"]["count"] == closed for p in PERIODS):
                raise ValueError("原始订单数和公开记录不一致")
            db.execute("""INSERT INTO admin_publications(account,slug,ordinal,body) VALUES (?,?,?,?)""",
                       (number, meta["id"], pos, json.dumps(entry,ensure_ascii=False,allow_nan=False,separators=(",",":"))))
            ids.remove(number)


def managed_catalog(users, path):
    location = users.execute("PRAGMA database_list").fetchone()[2]
    file = admin_file(Path(location).parent) if location else None
    if not file or not file.is_file():
        return public_catalog(path)
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        return [json.loads(r[0]) for r in db.execute("SELECT body FROM admin_publications ORDER BY ordinal")]


def managed_id(db, slug):
    row = db.execute("SELECT account FROM admin_publications WHERE slug=?", (slug,)).fetchone()
    if not row:
        raise HTTPException(404, "未找到对应的管理员账号")
    return row[0]


def private_detail(root, tenant_db, key, report_from, period):
    if not admin_file(root).is_file():
        return {}, {"sync": dict(ready=False, warning="历史订单迁移完成后可绑定探针")}
    with closing(tenant_db(ADMIN_OWNER)) as db:
        number = managed_id(db, key)
        private = dict(db.execute("SELECT login,server FROM accounts WHERE id=?", (number,)).fetchone())
        info = sync_info(db, number)
        info["last_published"] = db.execute("SELECT updated FROM admin_publications WHERE account=?", (number,)).fetchone()[0]
        state, _ = report_from(db, number, period)
        if state and state["state"] == "failed":
            info["warning"] = "本次统计未完成，保留上次公开数据"
        return private, {"sync": info, "calculation": state}


def affected_days(db, account, last):
    intervals = db.execute("SELECT first,last FROM admin_changed_intervals WHERE account=?", (account,))
    days = {day for start,end in intervals for day in range(start, min(last,end)+1)}
    for row in db.execute("SELECT opened FROM trades WHERE account=? AND closed IS NULL", (account,)):
        days.update(range(row[0]//DAY, last+1))
    return days


def publish_managed(db, job, bodies):
    """Commit all five periods and their public projection in the same guarded transaction."""
    account = job["account"]
    row = db.execute("SELECT body FROM admin_publications WHERE account=?", (account,)).fetchone()
    if not row:
        raise ValueError("管理员账号尚未关联公开记录")
    old = json.loads(row[0])
    reports = {period:json.loads(bodies[period]) for period in PERIODS}
    count = old["reports"]["day"]["summary"]["count"]
    if any(r.get("summary", {}).get("count",0) < count for r in reports.values()):
        raise ValueError("历史交易不完整，保留原公开记录")
    # Retain the dated review until the administrator explicitly requests a new one.
    metadata = pick(old["account"], ("id","label","platform","currency","account_type"))
    entry = public_entry(metadata, reports, old.get("review"), strategy=old["ea_strategy"])
    # Some imported historical peak amounts have a verified published rate, but
    # no intraday peak timestamp. Preserve that exact rate on an unchanged day.
    # A new peak or a correction to the original day must not inherit the old rate.
    past = {r["date"]: r for r in old["reports"]["day"]["periods"]}
    days = {r["date"]: r for r in reports["day"]["periods"]}
    for period, public_report in entry["reports"].items():
        original = {r["date"]: r for r in reports[period]["periods"]}
        for row in public_report["periods"]:
            if row.get("daily_loss_rate") is not None or row.get("daily_loss") is None:
                continue
            date = original[row["date"]].get("daily_loss_date")
            prev, current = past.get(date), days.get(date)
            if (prev and current and prev.get("daily_loss") == row["daily_loss"]
                    and all(prev.get(k) == current.get(k) for k in
                            ("count", "profit", "deposit", "withdrawal", "balance", "daily_loss"))):
                row["daily_loss_rate"] = prev.get("daily_loss_rate")
    db.execute("UPDATE admin_publications SET body=?,updated=?,generation=? WHERE account=?",
               (json.dumps(entry,ensure_ascii=False,allow_nan=False,separators=(",",":")),
                int(time()),job["generation"],account))
    if job["recalculate"]:
        db.execute("DELETE FROM admin_changed_intervals WHERE account=?", (account,))
