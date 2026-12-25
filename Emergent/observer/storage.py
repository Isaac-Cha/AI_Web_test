import csv
import io
import math
import os
import re
import sqlite3
from contextlib import closing, nullcontext
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("MT_OBSERVER_DB", ROOT / "runtime" / "observer" / "observer.sqlite3"))
EPOCH = datetime(1970, 1, 1)
DAY = 86_400_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
 id INTEGER PRIMARY KEY, platform TEXT NOT NULL, server TEXT NOT NULL, login TEXT NOT NULL,
 label TEXT NOT NULL, currency TEXT NOT NULL, opening REAL, full_history INTEGER NOT NULL,
 leverage REAL, account_type TEXT,
 UNIQUE(platform, server, login)
);
CREATE TABLE IF NOT EXISTS account_creation (
 account INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
 created_at INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS record_account_creation AFTER INSERT ON accounts
BEGIN
 INSERT INTO account_creation VALUES (NEW.id, CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER));
END;
CREATE TABLE IF NOT EXISTS retired_account_ids (
 platform TEXT NOT NULL, server TEXT NOT NULL, login TEXT NOT NULL, account_id INTEGER NOT NULL,
 PRIMARY KEY(platform,server,login)
);
CREATE TABLE IF NOT EXISTS trades (
 account INTEGER NOT NULL REFERENCES accounts(id), ticket TEXT NOT NULL, position TEXT, symbol TEXT NOT NULL,
 side TEXT NOT NULL, opened INTEGER NOT NULL, closed INTEGER, lots REAL NOT NULL, entry REAL NOT NULL,
 exit REAL, profit REAL, commission REAL NOT NULL, swap REAL NOT NULL, fee REAL NOT NULL,
 magic TEXT, origin TEXT, contract REAL, conversion REAL, comment TEXT, floating REAL, open_cost_booked REAL NOT NULL DEFAULT 0,
 PRIMARY KEY(account,ticket)
);
CREATE INDEX IF NOT EXISTS trade_times ON trades(account,closed,opened);
CREATE TABLE IF NOT EXISTS cash (
 account INTEGER NOT NULL REFERENCES accounts(id), ticket TEXT NOT NULL, time INTEGER NOT NULL,
 kind TEXT NOT NULL, amount REAL NOT NULL, comment TEXT, PRIMARY KEY(account,ticket)
);
CREATE INDEX IF NOT EXISTS cash_time ON cash(account,time);
CREATE TABLE IF NOT EXISTS cash_classifications (
 account INTEGER NOT NULL, ticket TEXT NOT NULL, time INTEGER NOT NULL, amount REAL NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('deposit','withdrawal','adjustment')), source TEXT NOT NULL,
 PRIMARY KEY(account,ticket), FOREIGN KEY(account,ticket) REFERENCES cash(account,ticket) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS snapshots (
 account INTEGER NOT NULL REFERENCES accounts(id), time INTEGER NOT NULL, balance REAL NOT NULL,
 equity REAL NOT NULL, credit REAL, floating REAL, margin REAL, margin_level REAL, PRIMARY KEY(account,time)
);
CREATE TABLE IF NOT EXISTS spread_snapshots (
 account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, symbol TEXT NOT NULL,
 time INTEGER NOT NULL, bid REAL NOT NULL, ask REAL NOT NULL, point REAL NOT NULL,
 PRIMARY KEY(account,symbol,time)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS public_position_snapshots (
 account INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
 generated INTEGER NOT NULL, time INTEGER NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS manual_spreads (
 account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, symbol TEXT NOT NULL,
 points REAL NOT NULL CHECK(points>=0), recorded TEXT NOT NULL, PRIMARY KEY(account,symbol)
);
CREATE TABLE IF NOT EXISTS report_cache (
 account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, period TEXT NOT NULL,
 signature TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(account,period)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS report_jobs (
 account INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
 generation INTEGER NOT NULL, state TEXT NOT NULL,
 candidates INTEGER NOT NULL, seconds INTEGER NOT NULL, recalculate INTEGER NOT NULL,
 queued_at REAL NOT NULL, updated_at REAL NOT NULL,
 phase TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
 priced INTEGER NOT NULL DEFAULT 0, pending INTEGER NOT NULL DEFAULT 0, error TEXT
);
CREATE TABLE IF NOT EXISTS report_input_revisions (
 account INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS quotes (
 account INTEGER NOT NULL REFERENCES accounts(id), symbol TEXT NOT NULL, time INTEGER NOT NULL,
 bid REAL NOT NULL, ask REAL NOT NULL, PRIMARY KEY(account,symbol,time,bid,ask)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS data_revisions (account INTEGER PRIMARY KEY, revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reference_alignment_state (
 account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, dataset TEXT NOT NULL,
 signature TEXT NOT NULL, PRIMARY KEY(account,dataset)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS risk_dirty_days (
 account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, day INTEGER NOT NULL,
 revision INTEGER NOT NULL, PRIMARY KEY(account,day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS quote_minutes (
 account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, symbol TEXT NOT NULL,
 time INTEGER NOT NULL, bid_low REAL NOT NULL, ask_high REAL NOT NULL, PRIMARY KEY(account,symbol,time)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS risk_quote_links (
 account INTEGER NOT NULL REFERENCES accounts(id), symbol TEXT NOT NULL,
 dataset TEXT NOT NULL, quote_account INTEGER NOT NULL, quote_symbol TEXT NOT NULL,
 offset_ms INTEGER NOT NULL, source TEXT NOT NULL, PRIMARY KEY(account,symbol)
);
CREATE TABLE IF NOT EXISTS risk_quote_alternates (
 account INTEGER NOT NULL REFERENCES accounts(id), symbol TEXT NOT NULL,
 dataset TEXT NOT NULL, quote_account INTEGER NOT NULL, quote_symbol TEXT NOT NULL,
 offset_ms INTEGER NOT NULL, source TEXT NOT NULL, PRIMARY KEY(account,symbol,dataset,quote_account,quote_symbol)
);
CREATE TABLE IF NOT EXISTS quote_libraries (
 dataset TEXT PRIMARY KEY, clock_revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS quote_library_clock_days (
 dataset TEXT NOT NULL REFERENCES quote_libraries(dataset) ON DELETE CASCADE,
 server TEXT NOT NULL, day INTEGER NOT NULL, offset_ms INTEGER NOT NULL,
 samples INTEGER NOT NULL, median_error REAL NOT NULL, PRIMARY KEY(dataset,server,day)
);
CREATE TABLE IF NOT EXISTS quote_library_clock_reviews (
 dataset TEXT NOT NULL REFERENCES quote_libraries(dataset) ON DELETE CASCADE,
 server TEXT NOT NULL, day INTEGER NOT NULL, offset_ms INTEGER NOT NULL,
 samples INTEGER NOT NULL, median_error REAL NOT NULL, evidence TEXT NOT NULL,
 PRIMARY KEY(dataset,server,day)
);
CREATE TABLE IF NOT EXISTS saved_risks (
 account INTEGER PRIMARY KEY REFERENCES accounts(id), revision INTEGER NOT NULL, candidates INTEGER NOT NULL,
 seconds INTEGER NOT NULL, source TEXT NOT NULL, body TEXT NOT NULL,
 track_live_revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS risk_scan_control (
 id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL CHECK(paused IN (0,1))
);
CREATE TABLE IF NOT EXISTS mt4_bars (
 account INTEGER NOT NULL REFERENCES accounts(id), symbol TEXT NOT NULL, time INTEGER NOT NULL,
 open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
 tick_volume INTEGER, spread_points INTEGER, PRIMARY KEY(account,symbol,time)
);
CREATE TABLE IF NOT EXISTS manual_funding (
 id INTEGER PRIMARY KEY, account INTEGER NOT NULL REFERENCES accounts(id),
 kind TEXT NOT NULL CHECK(kind IN ('initial','deposit','withdrawal')), time INTEGER,
 amount REAL NOT NULL CHECK(amount > 0), note TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS manual_initial_per_account ON manual_funding(account) WHERE kind='initial';
CREATE TABLE IF NOT EXISTS public_history_imports (
 account INTEGER NOT NULL REFERENCES accounts(id), digest TEXT NOT NULL, generated INTEGER NOT NULL,
 action TEXT NOT NULL, PRIMARY KEY(account,digest)
);
CREATE INDEX IF NOT EXISTS public_history_latest ON public_history_imports(account,generated);
CREATE TABLE IF NOT EXISTS public_mt5_deals (
 account INTEGER NOT NULL REFERENCES accounts(id), ticket TEXT NOT NULL, position TEXT NOT NULL,
 body TEXT NOT NULL, PRIMARY KEY(account,ticket)
);
CREATE INDEX IF NOT EXISTS public_mt5_by_position ON public_mt5_deals(account,position);
CREATE TABLE IF NOT EXISTS strategy_descriptions (
 account INTEGER PRIMARY KEY REFERENCES accounts(id), email_text TEXT NOT NULL, email_source TEXT NOT NULL,
 website_text TEXT NOT NULL, website_url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_reviews (
 account INTEGER PRIMARY KEY REFERENCES accounts(id), score INTEGER NOT NULL CHECK(score BETWEEN 0 AND 100),
 source TEXT NOT NULL, thesis TEXT NOT NULL, strengths TEXT NOT NULL, weaknesses TEXT NOT NULL,
 conclusion TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_evaluations (
 account INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
 body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_review_history (
 id INTEGER PRIMARY KEY, account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 score INTEGER NOT NULL, source TEXT NOT NULL, thesis TEXT NOT NULL, strengths TEXT NOT NULL,
 weaknesses TEXT NOT NULL, conclusion TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS statistics_images (
 id INTEGER PRIMARY KEY, account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 name TEXT NOT NULL, mime TEXT NOT NULL, digest TEXT NOT NULL, content BLOB NOT NULL,
 created TEXT NOT NULL, UNIQUE(account, digest)
);
CREATE TABLE IF NOT EXISTS lead_sources (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL,
 checked TEXT NOT NULL, finding TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS observer_leads (
 id INTEGER PRIMARY KEY, lead_key TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
 login TEXT NOT NULL, platform TEXT NOT NULL, server TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT '待登录' CHECK(status IN ('待登录','已登录','已导入','登录失败'))
);
CREATE TABLE IF NOT EXISTS observer_lead_links (
 lead INTEGER NOT NULL REFERENCES observer_leads(id), source TEXT NOT NULL REFERENCES lead_sources(id),
 url TEXT NOT NULL, posted TEXT, checked TEXT NOT NULL, PRIMARY KEY(lead,url)
);
CREATE TABLE IF NOT EXISTS observer_lead_accounts (
 lead INTEGER PRIMARY KEY REFERENCES observer_leads(id) ON DELETE CASCADE,
 account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS quote_days (
 account INTEGER NOT NULL REFERENCES accounts(id), symbol TEXT NOT NULL, day INTEGER NOT NULL,
 bid_low REAL, ask_high REAL, verified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account,symbol,day)
);
"""


def connect(path=None):
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.create_function("observer_server_key", 1, server_key, deterministic=True)
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    if "open_cost_booked" not in {row["name"] for row in db.execute("PRAGMA table_info(trades)")}:
        db.execute("ALTER TABLE trades ADD COLUMN open_cost_booked REAL NOT NULL DEFAULT 0")
        db.commit()
    if "track_live_revision" not in {row["name"] for row in db.execute("PRAGMA table_info(saved_risks)")}:
        db.execute("ALTER TABLE saved_risks ADD COLUMN track_live_revision INTEGER NOT NULL DEFAULT 1")
        db.commit()
    return db


def time_key(value):
    if not value:
        raise ValueError("缺少时间")
    raw = str(value).strip().replace("/", "-")
    raw = re.sub(r"^(\d{4})\.(\d\d)\.(\d\d)", r"\1-\2-\3", raw)
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo:
        raise ValueError("请先将时间转换为所选账号的服务器时间，再移除时区后缀")
    return (dt - EPOCH) // timedelta(milliseconds=1)


def day_number(value):
    return value // DAY


def as_time(value):
    return (EPOCH + timedelta(milliseconds=value)).isoformat(sep=" ", timespec="milliseconds")


def as_date(day):
    return (EPOCH + timedelta(days=day)).date()


def rows(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def number(value, field, *, optional=False, positive=False):
    if value is None or str(value).strip() == "":
        if optional:
            return None
        raise ValueError("缺少 " + field)
    if isinstance(value, bool):
        raise ValueError(field + " 必须是数字")
    raw = str(value).strip().replace(" ", "").replace("\u00a0", "")
    if "," in raw:
        if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
            raise ValueError(field + " 数字格式不明确，请用小数点并核对千位分隔符")
        raw = raw.replace(",", "")
    try:
        result = float(raw)
    except ValueError as exc:
        raise ValueError(field + " 不是有效数字") from exc
    if not math.isfinite(result) or (positive and result <= 0):
        raise ValueError(field + " 数值无效")
    return result


def clean(record, field, default=""):
    return str(record.get(field) or default).strip()


def server_key(value):
    normalized = " ".join((value or "").casefold().split())
    # MT4/MT5 is sometimes prepended by the probe UI or a manual account import,
    # while the broker's server name is the same. Ignore separators and spaces
    # so harmless display variations do not strand an otherwise matching login.
    normalized = re.sub(r"^mt[45][\s._-]+", "", normalized)
    return "".join(character for character in normalized if character.isalnum())


MARKET_SYMBOL = re.compile(
    r"(XAUUSD|GOLD|EURUSD|GBPUSD|AUDUSD|NZDUSD|USDJPY|BTCUSD)(?:[._-][A-Z0-9]+)*"
)


def market_key(symbol):
    value = symbol.strip().upper()
    match = MARKET_SYMBOL.fullmatch(value)
    base = match[1] if match else value
    return "XAUUSD" if base == "GOLD" else base


def matching_accounts(db, platform, server, login):
    return db.execute("""SELECT * FROM accounts WHERE platform=? AND login=? AND observer_server_key(server)=?
                         ORDER BY (server=?) DESC,id""", (platform, str(login), server_key(server), server)).fetchall()


def find_matching_account(db, platform, server, login):
    matches = matching_accounts(db, platform, server, login)
    if len(matches) > 1 and matches[0]["server"] != server:
        raise ValueError("工作台存在重复账号，请按已有服务器名称核对")
    return matches[0] if matches else None


def sync_exported_server(db, account, platform, login, server):
    if any(row["id"] != account for row in matching_accounts(db, platform, server, login)):
        raise ValueError("工作台存在服务器名称格式不同的重复账号，请先核对重复记录")
    db.execute("UPDATE accounts SET server=? WHERE id=? AND server!=?", (server, account, server))
    db.execute("""UPDATE observer_leads SET server=? WHERE platform=? AND login=?
                  AND observer_server_key(server)=? AND server!=?""", (server, platform, login, server_key(server), server))


def save_strategy_description(db, account, data):
    fields = []
    for name, limit in (("email_text", 5000), ("email_source", 200), ("website_text", 5000), ("website_url", 800)):
        value = data.get(name, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError("策略描述或来源长度超限")
        fields.append(value.strip())
    if fields[3]:
        from urllib.parse import urlsplit
        address = urlsplit(fields[3])
        if address.scheme not in ("http", "https") or not address.hostname or address.username or address.password:
            raise ValueError("网站来源需为有效的网址")
    db.execute("""INSERT INTO strategy_descriptions VALUES (?,?,?,?,?)
                  ON CONFLICT(account) DO UPDATE SET email_text=excluded.email_text,email_source=excluded.email_source,
                  website_text=excluded.website_text,website_url=excluded.website_url""", (account, *fields))


def account_fields(data):
    if not isinstance(data, dict):
        raise ValueError("请填写有效的账号信息")
    platform = clean(data, "platform").upper()
    if platform not in ("MT4", "MT5"):
        raise ValueError("请选择 MT4 或 MT5")
    server, login, label = (clean(data, field) for field in ("server", "login", "label"))
    currency = clean(data, "currency").upper()
    if not server or not login or not re.fullmatch(r"[A-Z0-9]{2,8}", currency):
        raise ValueError("请填写服务器、账号与账户币种")
    opening = number(data.get("opening"), "期初余额", optional=True)
    full_history = int(data.get("full_history") is True)
    leverage = number(data.get("leverage"), "杠杆", optional=True, positive=True)
    return platform, server, login, label or login, currency, opening, full_history, leverage, clean(data, "account_type")


def upsert_account(db, data, *, collector=False):
    fields = account_fields(data)
    with (nullcontext() if db.in_transaction else db):
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        existing = find_matching_account(db, *fields[:3])
        if existing:
            fields = (fields[0], existing["server"], *fields[2:])
        result = db.execute(
            """INSERT INTO accounts(id,platform,server,login,label,currency,opening,full_history,leverage,account_type)
            SELECT MAX(COALESCE((SELECT MAX(id) FROM accounts),0),
                       COALESCE((SELECT MAX(account_id) FROM retired_account_ids),0)) + 1,?,?,?,?,?,?,?,?,?
            WHERE NOT ? OR NOT EXISTS (SELECT 1 FROM retired_account_ids
                                     WHERE platform=? AND observer_server_key(server)=? AND login=?)
            ON CONFLICT(platform,server,login) DO UPDATE SET
            label=excluded.label,currency=excluded.currency,opening=excluded.opening,
            full_history=excluded.full_history,leverage=excluded.leverage,account_type=excluded.account_type
            RETURNING id""",
            (*fields, collector, fields[0], server_key(fields[1]), fields[2]),
        ).fetchone()
    return result["id"] if result else None


def remember_account_identity(db, account):
    db.execute("""INSERT INTO retired_account_ids VALUES (?,?,?,?) ON CONFLICT(platform,server,login)
                  DO UPDATE SET account_id=MAX(retired_account_ids.account_id,excluded.account_id)""",
               (account["platform"], account["server"], account["login"], account["id"]))


def edit_account(db, account_id, data):
    fields = account_fields(data)
    current = db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    if current is None:
        raise ValueError("账号不存在")
    if any(row["id"] != account_id for row in matching_accounts(db, *fields[:3])):
        raise ValueError("已有相同平台、服务器和账号的记录")
    if fields[:3] != (current["platform"], current["server"], current["login"]):
        remember_account_identity(db, current)
    db.execute("""UPDATE accounts SET platform=?,server=?,login=?,label=?,currency=?,opening=?,full_history=?,
                  leverage=?,account_type=? WHERE id=?""", (*fields, account_id))
    if current["currency"] != fields[4]:
        db.execute("DELETE FROM saved_risks WHERE account=?", (account_id,))
        changed(db, account_id)


def delete_account(db, account_id, identity):
    account = db.execute("SELECT id,platform,server,login FROM accounts WHERE id=?", (account_id,)).fetchone()
    if account is None:
        raise ValueError("账号不存在")
    if not isinstance(identity, dict) or any(account[field] != identity.get(field) for field in ("platform", "server", "login")):
        raise ValueError("账号信息已变更，请刷新后核对")
    remember_account_identity(db, account)
    dataset = Path(db.execute("PRAGMA database_list").fetchone()[2]).name
    for table in ("risk_quote_links", "risk_quote_alternates"):
        linked = db.execute(f"DELETE FROM {table} WHERE dataset=? AND quote_account=? RETURNING account",
                            (dataset, account_id)).fetchall()
        for row in linked:
            if row["account"] != account_id:
                changed(db, row["account"])
    tables = ("trades", "cash", "snapshots", "quotes", "quote_days", "mt4_bars", "data_revisions", "saved_risks",
              "risk_quote_links", "risk_quote_alternates", "manual_funding", "public_history_imports", "public_mt5_deals",
              "strategy_descriptions", "account_reviews", "statistics_images", "mt4_active", "mt5_deals", "histdata_months")
    for table in tables:
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
            db.execute(f"DELETE FROM {table} WHERE account=?", (account_id,))
    db.execute("DELETE FROM quote_libraries WHERE dataset LIKE ?", (f"%:account:{account_id}",))
    db.execute("DELETE FROM accounts WHERE id=?", (account_id,))


def require_collector_account(db, account, platform, server, login, currency):
    if not db.execute("""SELECT 1 FROM accounts WHERE id=? AND platform=? AND observer_server_key(server)=?
                         AND login=? AND currency=?""", (account, platform, server_key(server), str(login), currency.upper())).fetchone():
        raise ValueError("工作台账号已更改或删除，请核对终端后重新采集")


def decode(data):
    for encoding in ("utf-8-sig", "utf-16") if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeError:
            pass
    raise ValueError("文件编码无法识别")


CSV_REQUIRED = {
    "trades": {"ticket", "symbol", "side", "opened", "lots", "entry"},
    "cash": {"ticket", "kind", "time", "amount"},
    "snapshots": {"time", "balance", "equity"},
    "quotes": {"symbol", "time", "bid", "ask"},
    "quote_minutes": {"symbol", "time", "bid_low", "ask_high"},
    "spread_snapshots": {"symbol", "time", "bid", "ask", "point"},
    "mt4_bars": {"symbol", "time", "open", "high", "low", "close"},
    "quote_days": {"symbol", "date"},
}


def csv_rows(data, required=()):
    source = io.StringIO(decode(data), newline="")
    sample = source.readline()
    if not sample.strip():
        raise ValueError("CSV 没有表头")
    source.seek(0)
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(source, delimiter=delimiter, strict=True)
    try:
        header = [field.strip().lower() for field in next(reader, [])]
        if not header or not all(header) or len(header) != len(set(header)):
            raise ValueError("CSV 表头包含空列或重复列")
        missing = set(required) - set(header)
        if missing:
            raise ValueError("CSV 缺少必需列：" + "、".join(sorted(missing)))
        for values in reader:
            if not any(value.strip() for value in values):
                continue
            if len(values) != len(header):
                raise ValueError(f"CSV 第 {reader.line_num} 行列数与表头不符")
            yield dict(zip(header, values))
    except csv.Error as exc:
        raise ValueError(f"CSV 第 {reader.line_num} 行的引号或字段格式无效：{exc}") from exc


def parse_trade(item, *, ignore_empty_close=False):
    ticket, symbol, side = (clean(item, name) for name in ("ticket", "symbol", "side"))
    side = side.lower()
    if not ticket or not symbol or side not in ("buy", "sell"):
        raise ValueError("交易需要 ticket、symbol 和 buy/sell 方向")
    opened = time_key(item.get("opened"))
    closed = time_key(item["closed"]) if clean(item, "closed") else None
    if closed is not None and closed < opened:
        raise ValueError("平仓早于开仓")
    profit = number(item.get("profit"), "profit", optional=closed is None)
    lots = number(item.get("lots"), "lots")
    entry = number(item.get("entry"), "entry", positive=True)
    exit_price = number(item.get("exit"), "exit", optional=True, positive=True)
    costs = tuple(number(item.get(name), name, optional=True) or 0.0 for name in ("commission", "swap", "fee"))
    floating = number(item.get("floating"), "floating", optional=True)
    booked_cost = number(item.get("open_cost_booked"), "已单独入账的开仓费用", optional=True) or 0.0
    if lots <= 0:
        if (ignore_empty_close and lots == 0 and closed is not None and entry == exit_price and profit == 0
                and not any((*costs, floating, booked_cost))):
            return None
        raise ValueError("lots 数值无效")
    return (
        ticket, clean(item, "position") or ticket, symbol, side, opened, closed,
        lots, entry, exit_price, profit, *costs,
        clean(item, "magic"), clean(item, "origin").lower(),
        number(item.get("contract"), "contract", optional=True, positive=True),
        number(item.get("conversion"), "conversion", optional=True, positive=True), clean(item, "comment"),
        floating, booked_cost,
    )


def parse_import_trade(item):
    return parse_trade(item, ignore_empty_close=True)


def parse_cash(item):
    ticket, kind = (clean(item, name) for name in ("ticket", "kind"))
    kinds = {"deposit", "withdrawal", "credit", "bonus", "trade_fee", "rebate", "adjustment", "unknown", "terminal_balance"}
    if not ticket or kind not in kinds:
        raise ValueError("流水缺少票号或类型无法识别")
    value = number(item.get("amount"), "amount")
    comment = clean(item, "comment")
    if kind == "unknown":
        kind = kind_from_cash_comment(comment, value)
    if (kind == "deposit" and value <= 0) or (kind == "withdrawal" and value >= 0):
        raise ValueError("客户入金必须为正，出金必须为负")
    return ticket, time_key(item.get("time")), kind, value, comment


def kind_from_cash_comment(comment, amount):
    if amount > 0 and re.search(r"\bdeposits?\b|入金|存款|^\s*(?:TD|SD)\$", comment, re.I):
        return "deposit"
    if amount < 0 and re.search(r"\bwithdraw(?:al|als|n)?\b|出金|取款|提款|^\s*(?:(?:TW|SW)\$|WF\d+#)", comment, re.I):
        return "withdrawal"
    return "unknown"


def broker_funding(db, account):
    legacy_mt4 = db.execute("""SELECT 1 FROM accounts a JOIN public_history_imports p ON p.account=a.id
                               WHERE a.id=? AND a.platform='MT4' AND p.action IN ('initial','update') LIMIT 1""",
                            (account,)).fetchone() is not None
    funding = rows(db, """SELECT c.account,c.ticket,c.time,c.amount,c.comment,c.kind AS raw_kind,
                  COALESCE(v.kind,c.kind) AS kind,v.source AS classification_source,
                  (c.kind='terminal_balance' OR json_extract(d.body,'$.type')=2) AS terminal_balance
                  FROM cash c LEFT JOIN cash_classifications v
                  ON c.account=v.account AND c.ticket=v.ticket AND c.time=v.time AND c.amount=v.amount
                  LEFT JOIN public_mt5_deals d ON c.account=d.account AND c.ticket GLOB 'public-mt5-[0-9]*'
                       AND d.ticket=substr(c.ticket,12)
                  WHERE c.account=? ORDER BY c.time,c.ticket""", (account,))
    for item in funding:
        if item["terminal_balance"] or (legacy_mt4 and item["ticket"].isascii() and item["ticket"].isdigit()
                                         and item["raw_kind"] in ("unknown", "deposit", "withdrawal")):
            amount = item["amount"]
            kind = "deposit" if amount > 0 else "withdrawal" if amount < 0 else "adjustment"
            item.update(kind=kind, terminal_balance=True, classification_source="终端余额流水按方向归类")
        elif item["kind"] == "unknown":
            recognized = kind_from_cash_comment(item["comment"], item["amount"])
            if recognized != "unknown":
                item.update(kind=recognized, classification_source="按终端备注自动识别")
    return funding


def classify_funding(db, account, ticket, kind, source):
    flow = next((row for row in broker_funding(db, account) if row["ticket"] == ticket), None)
    if flow is None or flow["terminal_balance"] or flow["raw_kind"] not in ("unknown", "deposit", "withdrawal", "adjustment"):
        raise ValueError("找不到可核对的终端余额流水")
    if kind == "":
        db.execute("DELETE FROM cash_classifications WHERE account=? AND ticket=?", (account, ticket))
    else:
        if kind not in ("deposit", "withdrawal", "adjustment"):
            raise ValueError("资金分类无效")
        if kind == "deposit" and flow["amount"] <= 0 or kind == "withdrawal" and flow["amount"] >= 0:
            raise ValueError("资金方向与终端记录不符")
        db.execute("""INSERT INTO cash_classifications VALUES (?,?,?,?,?,?) ON CONFLICT(account,ticket)
                      DO UPDATE SET time=excluded.time,amount=excluded.amount,kind=excluded.kind,source=excluded.source""",
                   (account, ticket, flow["time"], flow["amount"], kind, source))
    changed(db, account)


def parse_snapshot(item):
    return (
        time_key(item.get("time")), number(item.get("balance"), "balance"), number(item.get("equity"), "equity"),
        *(number(item.get(name), name, optional=True) for name in ("credit", "floating", "margin", "margin_level")),
    )


def parse_quote(item):
    symbol = clean(item, "symbol")
    bid = number(item.get("bid"), "bid", positive=True)
    ask = number(item.get("ask"), "ask", positive=True)
    if not symbol or ask < bid:
        raise ValueError("报价缺少品种或 Ask 小于 Bid")
    return symbol, time_key(item.get("time")), bid, ask


def parse_spread_snapshot(item):
    quote = parse_quote(item)
    point = number(item.get("point"), "point", positive=True)
    if not math.isfinite((quote[3] - quote[2]) / point):
        raise ValueError("点差超出有效范围")
    return (*quote, point)


def parse_mt4_bar(item):
    symbol = clean(item, "symbol")
    opening, high, low, close_price = (number(item.get(key), key, positive=True)
                                        for key in ("open", "high", "low", "close"))
    time = time_key(item.get("time"))
    if not symbol or time % 60000 or low > min(opening, close_price) or high < max(opening, close_price):
        raise ValueError("M1 品种、整分钟起点或 OHLC 价格不一致")
    volume, spread = (number(item.get(key), key, optional=True) for key in ("tick_volume", "spread_points"))
    if any(value is not None and (value < 0 or not value.is_integer()) for value in (volume, spread)):
        raise ValueError("Tick 数量和点差点数应为非负整数")
    return symbol, time, opening, high, low, close_price, volume, spread


def parse_quote_day(item):
    symbol = clean(item, "symbol")
    if not symbol:
        raise ValueError("报价范围缺少品种")
    low = number(item.get("bid_low"), "bid_low", optional=True, positive=True)
    high = number(item.get("ask_high"), "ask_high", optional=True, positive=True)
    if low is None and high is None:
        raise ValueError("报价范围至少需要 Bid 低点或 Ask 高点")
    if low is not None and high is not None and high < low:
        raise ValueError("日 Ask 高点小于 Bid 低点")
    verified = clean(item, "verified")
    if verified not in ("", "0", "1"):
        raise ValueError("verified 需填 0 或 1")
    return symbol, day_number(time_key(item.get("date"))), low, high, int(verified == "1")


def parse_quote_minute(item):
    symbol = clean(item, "symbol")
    stamp = time_key(item.get("time"))
    low = number(item.get("bid_low"), "bid_low", positive=True)
    high = number(item.get("ask_high"), "ask_high", positive=True)
    if not symbol or stamp % 60_000 or high < low:
        raise ValueError("双边 M1 需要品种、整分钟起点，且 Ask 高点不得低于 Bid 低点")
    return symbol, stamp, low, high


IMPORTS = {
    "trades": (parse_import_trade, """
        INSERT INTO trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(account,ticket) DO UPDATE SET position=excluded.position,symbol=excluded.symbol,side=excluded.side,
        opened=excluded.opened,closed=excluded.closed,lots=excluded.lots,entry=excluded.entry,exit=excluded.exit,
        profit=excluded.profit,commission=excluded.commission,swap=excluded.swap,fee=excluded.fee,
        magic=excluded.magic,origin=excluded.origin,contract=COALESCE(excluded.contract,trades.contract),
        conversion=COALESCE(excluded.conversion,trades.conversion),
        comment=CASE WHEN excluded.comment='' AND trades.comment LIKE 'observer-sl=%' THEN trades.comment ELSE excluded.comment END,
        floating=excluded.floating,open_cost_booked=excluded.open_cost_booked
        WHERE trades.closed IS NULL OR excluded.closed IS NOT NULL
    """),
    "cash": (parse_cash, """
        INSERT INTO cash VALUES (?,?,?,?,?,?) ON CONFLICT(account,ticket) DO UPDATE SET
        time=excluded.time,amount=excluded.amount,
        kind=CASE WHEN cash.time=excluded.time AND cash.amount=excluded.amount
                       AND excluded.kind='unknown' AND excluded.comment='' THEN cash.kind ELSE excluded.kind END,
        comment=CASE WHEN cash.time=excluded.time AND cash.amount=excluded.amount AND excluded.comment=''
                     THEN cash.comment ELSE excluded.comment END
    """),
    "snapshots": (parse_snapshot, """
        INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(account,time) DO UPDATE SET
        balance=excluded.balance,equity=excluded.equity,credit=excluded.credit,
        floating=excluded.floating,margin=excluded.margin,margin_level=excluded.margin_level
    """),
    "quotes": (parse_quote, "INSERT OR IGNORE INTO quotes VALUES (?,?,?,?,?)"),
    "quote_minutes": (parse_quote_minute, """
        INSERT INTO quote_minutes VALUES (?,?,?,?,?) ON CONFLICT(account,symbol,time) DO UPDATE SET
        bid_low=excluded.bid_low,ask_high=excluded.ask_high
    """),
    "spread_snapshots": (parse_spread_snapshot, """
        INSERT INTO spread_snapshots VALUES (?,?,?,?,?,?) ON CONFLICT(account,symbol,time) DO UPDATE SET
        bid=excluded.bid,ask=excluded.ask,point=excluded.point
    """),
    "mt4_bars": (parse_mt4_bar, """
        INSERT INTO mt4_bars VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(account,symbol,time) DO UPDATE SET
        open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,
        tick_volume=excluded.tick_volume,spread_points=excluded.spread_points
    """),
    "quote_days": (parse_quote_day, """
        INSERT INTO quote_days VALUES (?,?,?,?,?,?) ON CONFLICT(account,symbol,day) DO UPDATE SET
        bid_low=excluded.bid_low,ask_high=excluded.ask_high,verified=excluded.verified
    """),
}


def changed(db, account):
    db.execute("""INSERT INTO data_revisions VALUES (?,1) ON CONFLICT(account)
                  DO UPDATE SET revision=revision+1""", (account,))


def mark_risk_days(db, account, days):
    db.executemany("""INSERT INTO risk_dirty_days
                       VALUES (?,?,COALESCE((SELECT revision FROM data_revisions WHERE account=?),0))
                       ON CONFLICT(account,day) DO UPDATE SET revision=excluded.revision""",
                   ((account, day, account) for day in days))


def risk_scan_paused(db):
    row = db.execute("SELECT paused FROM risk_scan_control WHERE id=1").fetchone()
    return bool(row and row[0])


def import_records(db, account, kind, records, *, diagnostics=None):
    parser, sql = IMPORTS[kind]
    count = 0
    skipped = 0
    batch = []
    risk_days = set()
    for index, item in enumerate(records, 1):
        try:
            record = parser(item)
        except (TypeError, ValueError) as exc:
            ticket = clean(item, "ticket")
            detail = f"（票号 {ticket[:80]}）" if ticket else ""
            raise ValueError(f"{kind} 第 {index} 条记录{detail}：{exc}") from exc
        if record is None:
            skipped += 1
            continue
        if kind == "quote_days":
            risk_days.add(record[1])
        elif kind in ("quotes", "quote_minutes"):
            risk_days.add(day_number(record[1]))
        batch.append((account, *record))
        count += 1
        if len(batch) == 4096:
            db.executemany(sql, batch)
            batch.clear()
    if batch:
        db.executemany(sql, batch)
    if count and kind in ("mt4_bars", "spread_snapshots"):
        db.execute("""INSERT INTO report_input_revisions VALUES (?,1) ON CONFLICT(account)
                      DO UPDATE SET revision=revision+1""", (account,))
    elif count:
        changed(db, account)
        if risk_days:
            mark_risk_days(db, account, risk_days)
    if skipped and diagnostics is not None:
        diagnostics["ignored_zero_volume"] = skipped
    return count


class ReportTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.line = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.line = []
        elif tag in ("td", "th") and self.line is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.line is not None:
            self.line.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.line is not None:
            self.rows.append(self.line)
            self.line = None
            self.cell = None


def mt4_report(data):
    parser = ReportTable()
    parser.feed(decode(data))
    trades, cash = [], []
    recognized = False
    for cells in parser.rows:
        if len(cells) >= 6 and cells[0].lower() in ("ticket", "订单", "单号", "订单号"):
            recognized = True
        if not recognized or len(cells) < 4 or not cells[0].isdigit():
            continue
        ticket, opened, kind = cells[:3]
        kind = kind.strip().lower()
        if kind in ("balance", "credit", "余额", "信用金"):
            comment = cells[3] if len(cells) > 4 else ""
            amount = number(cells[-1], "余额流水")
            flow = "credit" if kind in ("credit", "信用金") else kind_from_cash_comment(comment, amount)
            cash.append(dict(ticket=ticket, time=opened, kind=flow, amount=amount, comment=comment))
        elif kind in ("buy", "sell") and len(cells) >= 14:
            _, _, _, lots, symbol, entry, _, _, close_time, exit_price, commission, taxes, swap, profit = cells[:14]
            trades.append(dict(ticket=ticket, opened=opened, closed=close_time, side=kind, lots=lots,
                               symbol=symbol, entry=entry, exit=exit_price, profit=profit if close_time else "",
                               commission=commission, fee=taxes, swap=swap, comment=" ".join(cells[14:])))
    if not trades and not cash:
        raise ValueError("未找到 MT4 HTML 报表的标准订单表，可改用本工作台 CSV 格式")
    return {"trades": trades, "cash": cash}


def manual_funding_rows(db, account, broker_cash=None):
    if broker_cash is None:
        broker_cash = broker_funding(db, account)
    manual = rows(db, "SELECT * FROM manual_funding WHERE account=? ORDER BY time,id", (account,))
    matched = set()
    for entry in manual:
        kind = "deposit" if entry["kind"] == "initial" else entry["kind"]
        value = -entry["amount"] if kind == "withdrawal" else entry["amount"]
        stamp = entry["time"]
        entry["status"] = "仅显示本金" if stamp is None else "纳入资金流水"
        candidates = [flow for flow in broker_cash if stamp is not None and flow["ticket"] not in matched
                      and flow["kind"] in (kind, "unknown") and abs(flow["time"] - stamp) <= 60000
                      and abs(flow["amount"] - value) < 0.000001]
        verified = [flow for flow in candidates if flow["kind"] == kind]
        if verified or len(candidates) == 1:
            nearest = min(verified or candidates, key=lambda flow: abs(flow["time"] - stamp))
            matched.add(nearest["ticket"])
            entry["status"] = "已有终端流水"
            if nearest["kind"] == "unknown":
                entry["matched_unknown"] = nearest["ticket"]
        elif candidates:
            entry["status"] = "匹配多笔终端流水，请按票号核对"
        elif entry["kind"] == "initial" and stamp is not None:
            # Match the entire opening deposit group, never an arbitrary subset of ledger entries.
            parts = [flow for flow in broker_cash if flow["time"] <= stamp and flow["kind"] != "credit"]
            if (parts and parts[-1]["time"] >= stamp - 60000
                    and all(day_number(flow["time"]) == day_number(stamp) and flow["amount"] > 0
                            and flow["kind"] in ("deposit", "unknown") and flow["ticket"] not in matched for flow in parts)
                    and abs(math.fsum(flow["amount"] for flow in parts) - value) < 0.000001):
                tickets = [flow["ticket"] for flow in parts]
                matched.update(tickets)
                entry.update(status="已有终端流水", initial_tickets=tickets)
        if entry["kind"] == "initial" and entry["status"] != "已有终端流水" and any(
            flow["kind"] == "deposit" for flow in broker_cash
        ):
            entry["status"] = "采用终端首笔入金"
        entry["time_label"] = as_time(stamp) if stamp is not None else None
    return manual


def effective_funding(db, account):
    cash = broker_funding(db, account)
    for entry in manual_funding_rows(db, account, cash):
        tickets = set(entry.get("initial_tickets", ()))
        for flow in cash:
            if flow["ticket"] in tickets:
                flow["kind"] = "deposit"
            if flow["ticket"] == entry.get("matched_unknown"):
                flow["kind"] = "withdrawal" if entry["kind"] == "withdrawal" else "deposit"
                flow["classification_source"] = "匹配人工资金记录"
        if entry["status"] != "纳入资金流水":
            continue
        kind = "deposit" if entry["kind"] == "initial" else entry["kind"]
        cash.append(dict(account=account, ticket="manual-" + str(entry["id"]), time=entry["time"], kind=kind,
                         amount=entry["amount"] if kind == "deposit" else -entry["amount"], comment=entry["note"]))
    return sorted(cash, key=lambda flow: (flow["time"], flow["ticket"]))


def save_manual_funding(db, account, data):
    if not db.execute("SELECT id FROM accounts WHERE id=?", (account,)).fetchone():
        raise ValueError("账号不存在")
    kind = data.get("kind")
    if kind not in ("initial", "deposit", "withdrawal"):
        raise ValueError("资金类型无效")
    amount = number(data.get("amount"), "金额", positive=True)
    if amount > 1e15:
        raise ValueError("金额超出录入范围")
    note = data.get("note", "")
    if not isinstance(note, str) or len(note) > 1000:
        raise ValueError("备注最多 1000 字")
    stamp = time_key(data["time"]) if data.get("time") else None
    if kind != "initial" and stamp is None:
        raise ValueError("请填写出入金的服务器时间")
    record_id = data.get("id")
    if record_id:
        match = db.execute("SELECT kind FROM manual_funding WHERE id=? AND account=?", (record_id, account)).fetchone()
        if not match:
            raise ValueError("该资金记录不存在")
        if (match["kind"] == "initial") != (kind == "initial"):
            raise ValueError("初始入金与后续流水请分别编辑")
    elif kind == "initial":
        existing = db.execute("SELECT id FROM manual_funding WHERE account=? AND kind='initial'", (account,)).fetchone()
        record_id = existing["id"] if existing else None
    if record_id:
        db.execute("UPDATE manual_funding SET kind=?,time=?,amount=?,note=? WHERE account=? AND id=?",
                   (kind, stamp, amount, note.strip(), account, record_id))
    else:
        cursor = db.execute("INSERT INTO manual_funding(account,kind,time,amount,note) VALUES(?,?,?,?,?)",
                            (account, kind, stamp, amount, note.strip()))
        record_id = cursor.lastrowid
    return record_id


def account_data(db, account):
    details = db.execute("SELECT * FROM accounts WHERE id=?", (account,)).fetchone()
    if details is None:
        raise ValueError("账号不存在")
    return dict(details), rows(db, "SELECT * FROM trades WHERE account=? ORDER BY opened, ticket", (account,)), effective_funding(
        db, account
    ), rows(db, "SELECT * FROM snapshots WHERE account=? ORDER BY time", (account,))
