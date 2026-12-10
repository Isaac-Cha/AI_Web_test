import csv
import hashlib
import io
import json
import re
from datetime import timedelta

from collectors.mt5_bridge import deal_cash, is_balanceless_cancellation, normalize
from report_jobs import enqueue_report
from storage import decode, import_records, market_key, number, parse_trade, server_key, sync_exported_server, time_key


FORMAT = "observer-public-history-v1"
SNAPSHOT_FORMAT = "observer-public-history-v2"
SPREAD_FORMAT = "observer-public-history-v3"
POSITIONS_FORMAT = "observer-public-history-v4"
CASH_COMMENT_FORMAT = "observer-public-history-v5"
ACCOUNT_TYPES = {"demo": "模拟", "real": "实盘", "contest": "模拟"}
DEMO_SUFFIX = re.compile(r"demo(?:[\s._-]*[0-9]+)?\Z", re.IGNORECASE | re.ASCII)
FIELDS = ("kind", "ticket", "position", "symbol", "side", "opened", "closed", "lots", "entry", "exit",
          "profit", "commission", "swap", "fee", "magic", "origin", "cash_kind", "amount", "deal_type",
          "deal_entry", "reason")


class InitialAccountUnavailable(ValueError):
    pass


def demo_server(server):
    match = DEMO_SUFFIX.search(server.strip())
    if not match or not match.start():
        return bool(match)
    before = match.string[match.start() - 1]
    return not before.isascii() or not before.isalnum() or (
        match.group().startswith("D") and (before.islower() or before.isdigit())
    )


def initial_account(db, identity):
    platform, server, login, currency = identity
    candidates = db.execute("""SELECT id,server FROM accounts
                               WHERE platform=? AND login=?""", (platform, login))
    matches = [row["id"] for row in candidates if server_key(row["server"]) == server_key(server)]
    label = f"{platform} {server} {login}（{currency}）"
    if not matches:
        raise InitialAccountUnavailable(f"等待工作台添加或核对账号 {label}")
    if len(matches) > 1:
        raise InitialAccountUnavailable(f"工作台有多个匹配账号 {label}，请核对后重试")
    return matches[0]


def can_replace_symbol_currency(db, account, current, exported, records):
    if len(current) <= 3 or not re.fullmatch(r"[A-Z0-9]{2,8}", exported):
        return False
    if not any(row["symbol"] and market_key(row["symbol"]) == market_key(current) for row in records):
        return False
    return not db.execute("""
        SELECT 1 FROM accounts WHERE id=:account AND opening IS NOT NULL
        UNION ALL SELECT 1 FROM trades WHERE account=:account
        UNION ALL SELECT 1 FROM cash WHERE account=:account
        UNION ALL SELECT 1 FROM manual_funding WHERE account=:account
        UNION ALL SELECT 1 FROM snapshots WHERE account=:account
        UNION ALL SELECT 1 FROM public_history_imports WHERE account=:account
        UNION ALL SELECT 1 FROM public_mt5_deals WHERE account=:account
        LIMIT 1
    """, {"account": account}).fetchone()


def read_bundle(body):
    reader = csv.reader(io.StringIO(decode(body), newline=""), delimiter=";", strict=True)
    try:
        manifest = next(reader, [])
        header = next(reader, [])
        lengths = {FORMAT: 8, SNAPSHOT_FORMAT: 15, SPREAD_FORMAT: 20, POSITIONS_FORMAT: 20, CASH_COMMENT_FORMAT: 20}
        fields = FIELDS + ("comment",) if manifest and manifest[0] == CASH_COMMENT_FORMAT else FIELDS
        if not manifest or lengths.get(manifest[0]) != len(manifest) or tuple(header) != fields:
            raise ValueError("请选择互联网版探针导出的原始 CSV")
        version, platform, server, login, currency, mode, action, generated, *snapshot_fields = manifest
        platform, server, login, currency = platform.strip().upper(), server.strip(), login.strip(), currency.strip().upper()
        mode, action = mode.strip().lower(), action.strip().lower()
        has_positions = version in (POSITIONS_FORMAT, CASH_COMMENT_FORMAT)
        actions = ("initial", "update", "positions") if has_positions else ("initial", "update")
        if platform not in ("MT4", "MT5") or action not in actions:
            raise ValueError("请选择互联网版探针导出的账号历史")
        if not server or not login or not currency:
            raise ValueError("导出包缺少服务器、账号或币种")
        generated = time_key(generated)
        snapshot = dict(zip(("time", "balance", "equity", "credit", "floating", "margin", "margin_level"),
                            snapshot_fields[:7])) if version != FORMAT else None
        if version in (SPREAD_FORMAT, POSITIONS_FORMAT, CASH_COMMENT_FORMAT) and any(snapshot_fields[7:]):
            if not all(snapshot_fields[7:]):
                raise ValueError("导出包的点差快照不完整")
            snapshot["spread"] = dict(zip(("symbol", "time", "bid", "ask", "point"), snapshot_fields[7:]))
        records = []
        found = set()
        for row in reader:
            if not row or not any(row):
                continue
            if len(row) != len(fields) or not row[1].isdigit() or int(row[1]) <= 0:
                raise ValueError(f"第 {reader.line_num} 行的字段或票号无效")
            is_position = row[0] == "position"
            if (is_position and not has_positions) or (action == "positions" and not is_position):
                raise ValueError(f"第 {reader.line_num} 行的持仓类型与导出包不匹配")
            key = is_position, row[1]
            if key in found:
                raise ValueError(f"第 {reader.line_num} 行有重复票号")
            found.add(key)
            records.append(dict(zip(fields, row)))
    except csv.Error as error:
        raise ValueError(f"历史包格式无效：{error}") from error
    if not records and snapshot is None:
        raise ValueError("历史包没有成交或资金流水")
    if has_positions:
        snapshot["positions"] = [record for record in records if record["kind"] == "position"]
        records = [record for record in records if record["kind"] != "position"]
    account_type = "模拟" if demo_server(server) else ACCOUNT_TYPES.get(mode)
    return (platform, server, login, currency), account_type, action, generated, records, snapshot


def store_positions(db, account, generated, snapshot):
    stamp = time_key(snapshot["time"])
    positions = []
    for record in snapshot["positions"]:
        ticket, _, symbol, side, opened, closed, lots, entry, *_ = parse_trade(record)
        if closed is not None or opened > stamp + 999:
            raise ValueError(f"持仓票号 {ticket} 的时间晚于持仓快照或已平仓")
        floating = number(record["profit"], "持仓浮动盈亏")
        costs = (number(record[key], key, optional=True) or 0.0 for key in ("swap", "commission"))
        positions.append(dict(ticket=ticket, symbol=symbol, side=side, opened=opened, lots=lots,
                              entry=entry, floating=floating + sum(costs)))
    db.execute("""INSERT INTO public_position_snapshots VALUES (?,?,?,?) ON CONFLICT(account) DO UPDATE SET
                  generated=excluded.generated,time=excluded.time,body=excluded.body
                  WHERE excluded.generated>=public_position_snapshots.generated
                    AND excluded.time>=public_position_snapshots.time""",
               (account, generated, stamp, json.dumps(positions, separators=(",", ":"), ensure_ascii=False)))
    return len(positions)


def raw_mt5(record):
    if record["kind"] != "deal":
        raise ValueError("MT5 历史包只支持实际成交记录")
    try:
        kind = int(record["deal_type"])
        entry = int(record["deal_entry"])
        reason = int(record["reason"])
        position = int(record["position"])
        magic = int(record["magic"])
    except ValueError as error:
        raise ValueError("MT5 成交编号或成交类型无效") from error
    trade = kind in (0, 1)
    if min(kind, entry, reason, position) < 0 or trade and (not position or entry not in (0, 1, 2, 3)):
        raise ValueError("MT5 实际成交缺少有效持仓关联")
    if trade and not record["symbol"]:
        raise ValueError("MT5 成交缺少品种")
    return dict(ticket=record["ticket"], position_id=position, type=kind, entry=entry, reason=reason, magic=magic,
                symbol=record["symbol"], time_msc=time_key(record["closed"]), comment=record.get("comment", ""),
                volume=number(record["lots"], "手数", positive=trade),
                price=number(record["entry"], "成交价", positive=trade),
                cash_hint=record["cash_kind"],
                **{field: number(record[field], field, optional=True) or 0.0
                   for field in ("profit", "commission", "swap", "fee")})


def merge_mt5(db, account, records):
    affected, flows = set(), []
    for record in records:
        raw = raw_mt5(record)
        content = json.dumps(raw, sort_keys=True)
        previous = db.execute("SELECT position,body FROM public_mt5_deals WHERE account=? AND ticket=?",
                              (account, raw["ticket"])).fetchone()
        if previous and previous["body"] == content:
            continue
        current_position = str(raw["position_id"]) if raw["type"] in (0, 1) else ""
        db.execute("""INSERT INTO public_mt5_deals VALUES (?,?,?,?) ON CONFLICT(account,ticket)
                      DO UPDATE SET position=excluded.position,body=excluded.body""",
                   (account, raw["ticket"], current_position, content))
        if previous and previous["position"]:
            affected.add(previous["position"])
        if current_position or is_balanceless_cancellation(raw):
            db.execute("DELETE FROM cash WHERE account=? AND ticket=?", (account, "public-" + "mt5-" + raw["ticket"]))
            if current_position:
                affected.add(current_position)
        else:
            flow = deal_cash(raw, timedelta())
            flow["ticket"] = "public-" + flow["ticket"]
            flows.append(flow)
    trades = []
    orphan_count = 0
    for position in affected:
        history = [json.loads(row[0]) for row in db.execute(
            "SELECT body FROM public_mt5_deals WHERE account=? AND position=?", (account, position)
        )]
        history.sort(key=lambda row: (row["time_msc"], int(row["ticket"])))
        legs, orphans, entry_costs = normalize(history, timedelta(), lambda _symbol: (None, None))
        orphan_count += len(orphans)
        db.execute("DELETE FROM trades WHERE account=? AND position=? AND ticket LIKE 'public-mt5-%'", (account, position))
        for event in history:
            db.execute("DELETE FROM cash WHERE account=? AND ticket=?", (account, "public-mt5-entry-" + event["ticket"]))
        for leg in legs:
            leg["ticket"] = "public-" + leg["ticket"]
        for cost in entry_costs:
            cost["ticket"] = "public-" + cost["ticket"]
        trades.extend(legs)
        flows.extend(entry_costs)
    return {"trades": import_records(db, account, "trades", trades),
            "cash": import_records(db, account, "cash", flows), "unmatched_deals": orphan_count}


def import_public_history(db, account, data, *, resolve_account=None):
    identity, account_type, action, generated, records, snapshot = read_bundle(data)
    automatic = account is None and resolve_account is None
    if automatic and action != "initial":
        raise ValueError("自动导入入口只接收初次调取的历史包")
    digest = hashlib.sha256(data).hexdigest()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if resolve_account:
            account = resolve_account(db, identity, account_type, action)
        elif automatic:
            account = initial_account(db, identity)
        record = db.execute("SELECT platform,server,login,currency,account_type FROM accounts WHERE id=?", (account,)).fetchone()
        if record is None:
            raise ValueError("请选择要导入的观摩账号")
        fields = ("平台", "服务器", "账号", "币种")
        actual = (record["platform"].strip().upper(), server_key(record["server"]), record["login"].strip(),
                  record["currency"].strip().upper())
        expected = (identity[0], server_key(identity[1]), identity[2], identity[3])
        sync_currency = (actual[3] != expected[3] and action == "initial"
                         and actual[:3] == expected[:3]
                         and can_replace_symbol_currency(db, account, actual[3], expected[3], records))
        if sync_currency:
            actual = (*actual[:3], expected[3])
        mismatches = [f"{field}（工作台「{local or '未填写'}」，导出包「{exported}」）"
                      for field, local, exported, a, b in zip(fields, record, identity, actual, expected) if a != b]
        if mismatches:
            error = InitialAccountUnavailable if automatic else ValueError
            raise error("导出包与所选账号以下字段不匹配：" + "；".join(mismatches))
        latest = db.execute("""SELECT generated FROM public_history_imports
                               WHERE account=? AND action IN ('initial','update') ORDER BY generated DESC LIMIT 1""",
                            (account,)).fetchone()
        duplicate = db.execute("SELECT 1 FROM public_history_imports WHERE account=? AND digest=?", (account, digest)).fetchone()
        if not latest and action == "update":
            raise ValueError("请先上传该账号通过「初次调取」导出的历史包")
        if action != "positions" and latest and generated < latest["generated"]:
            if duplicate:
                return {"trades": 0, "cash": 0, "unmatched_deals": 0, "snapshots": 0}
            raise ValueError("该文件早于最近一次成功导入，请上传最新导出")
        if action == "positions":
            current = db.execute("SELECT generated FROM public_position_snapshots WHERE account=?", (account,)).fetchone()
            if current and generated < current[0] and not duplicate:
                raise ValueError("该持仓快照早于已有快照，请上传最新导出")
        if record["server"] != identity[1]:
            sync_exported_server(db, account, identity[0], identity[2], identity[1])
        if sync_currency:
            db.execute("UPDATE accounts SET currency=? WHERE id=?", (identity[3], account))
        if account_type and (not record["account_type"] or (resolve_account and
                             record["account_type"] == "实盘" and demo_server(identity[1]))):
            db.execute("UPDATE accounts SET account_type=? WHERE id=?", (account_type, account))
        if duplicate:
            return {"trades": 0, "cash": 0, "unmatched_deals": 0, "snapshots": 0}
        if action == "positions":
            counts = {"trades": 0, "cash": 0, "unmatched_deals": 0}
        elif identity[0] == "MT5":
            counts = merge_mt5(db, account, records)
        else:
            trades, flows = [], []
            for record in records:
                if record["kind"] == "trade" and record["closed"]:
                    trades.append(record)
                elif record["kind"] == "cash":
                    kind = record["cash_kind"]
                    if kind in ("unknown", "deposit", "withdrawal", "terminal_balance"):
                        kind = "terminal_balance"
                    flows.append(dict(ticket=record["ticket"], time=record["closed"],
                                      kind=kind, amount=record["amount"], comment=record.get("comment", "")))
                else:
                    raise ValueError("MT4 历史包包含不支持的记录")
            counts = {"unmatched_deals": 0}
            counts["trades"] = import_records(db, account, "trades", trades, diagnostics=counts)
            counts["cash"] = import_records(db, account, "cash", flows)
        if snapshot:
            counts["snapshots"] = import_records(db, account, "snapshots", [snapshot])
            if "spread" in snapshot:
                counts["spread_snapshots"] = import_records(db, account, "spread_snapshots", [snapshot["spread"]])
            if "positions" in snapshot:
                counts["positions"] = store_positions(db, account, generated, snapshot)
        db.execute("INSERT INTO public_history_imports VALUES (?,?,?,?)", (account, digest, generated, action))
        scan = action == "initial" or (action == "update" and bool(counts["trades"]))
        enqueue_report(db, account, recalculate=scan, replace=True)
    return counts
