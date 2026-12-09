import argparse
import json
import sys
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage import connect, find_matching_account, import_records, require_collector_account, upsert_account


def utc_text(ms, shift):
    return (datetime.fromtimestamp(ms / 1000, tz=timezone.utc) + shift).replace(tzinfo=None).isoformat(
        sep=" ", timespec="milliseconds")


def source(reason):
    if reason == 3:
        return "expert"
    if reason in (0, 1, 2):
        return "manual"
    return ""


def cash_kind(deal):
    kind = deal["type"]
    if kind == 2:
        return "terminal_balance"
    if kind == 3:
        return "credit"
    if kind == 6:
        return "bonus"
    if kind in (7, 8, 9, 10, 11):
        return "trade_fee"
    if kind in (4, 5, 12, 13, 14, 15, 16, 17):
        return "adjustment"
    return "unknown"


def deal_cash(deal, shift):
    value = sum(deal.get(key, 0) for key in ("profit", "commission", "swap", "fee"))
    return dict(ticket="mt5-" + str(deal["ticket"]), time=utc_text(deal["time_msc"], shift),
                kind=cash_kind(deal), amount=value, comment=deal["comment"])


def is_balanceless_cancellation(deal):
    # MT5 records the cash impact of a canceled deal as a separate balance operation.
    return deal["type"] in (13, 14) and all(deal.get(field, 0) == 0 for field in ("profit", "commission", "swap", "fee"))


def normalize(deals, shift, factors):
    """Match actual exits to entries proportionally to preserve the position's average price."""
    trades, residual, orphans, entry_fees = [], [], [], []
    for event in deals:
        direction = "buy" if event["type"] == 0 else "sell"
        symbol = event["symbol"]
        contract, conversion = factors(symbol)
        stamp = utc_text(event["time_msc"], shift)
        position = str(event["position_id"])
        remaining = event["volume"]
        commission, fee = event["commission"], event["fee"]
        if event["entry"] in (1, 2, 3):
            before = sum(record["lots"] for record in residual)
            matched = min(remaining, before)
            if matched < 1e-8 or remaining > before + 1e-8 and event["entry"] != 2:
                orphans.append(event)
                continue
            if any(item["side"] == direction or item["symbol"] != symbol for item in residual):
                orphans.append(event)
                continue
            exit_fraction = matched / remaining
            keep = []
            for lot in residual:
                volume = matched * lot["lots"] / before
                position_fraction = volume / lot["lots"]
                exit_share = volume / matched
                trades.append(dict(lot, ticket=f'mt5-{event["ticket"]}-{lot["ticket"]}',
                                   closed=stamp, exit=event["price"], lots=volume, profit=event["profit"] * exit_share,
                                   commission=lot["commission"] * position_fraction + commission * exit_fraction * exit_share,
                                   fee=lot["fee"] * position_fraction + fee * exit_fraction * exit_share,
                                   swap=event["swap"] * exit_share, floating=None,
                                   open_cost_booked=(lot["commission"] + lot["fee"]) * position_fraction))
                if lot["lots"] - volume > 1e-8:
                    keep.append(dict(lot, lots=lot["lots"] - volume, commission=lot["commission"] * (1-position_fraction),
                                     fee=lot["fee"] * (1-position_fraction)))
            residual = keep
            remaining -= matched
            commission *= 1 - exit_fraction
            fee *= 1 - exit_fraction
        if event["entry"] in (0, 2) and remaining > 1e-8:
            if any(item["side"] != direction or item["symbol"] != symbol for item in residual):
                orphans.append(event)
                continue
            if commission or fee:
                entry_fees.append(dict(ticket="mt5-entry-" + str(event["ticket"]), time=stamp, kind="trade_fee",
                                       amount=commission + fee, comment="MT5 开仓费用"))
            residual.append(dict(ticket=str(event["ticket"]), position=position, symbol=symbol, side=direction,
                                 opened=stamp, closed=None, lots=remaining, entry=event["price"],
                                 commission=commission, fee=fee, swap=0, magic=str(event["magic"]),
                                 origin=source(event["reason"]), contract=contract, conversion=conversion,
                                 comment=event["comment"]))
    for lot in residual:
        lot["ticket"] = "mt5-open-" + lot["ticket"]
    return trades + residual, orphans, entry_fees


def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS mt5_deals (
        account INTEGER NOT NULL, ticket INTEGER NOT NULL, position INTEGER NOT NULL, time INTEGER NOT NULL,
        body TEXT NOT NULL, PRIMARY KEY(account,ticket)
    );
    CREATE INDEX IF NOT EXISTS mt5_position ON mt5_deals(account,position,time,ticket);
    """)


def collect(mt, db, account, identity, shift):
    current = mt.account_info()
    if current is None or (current.login, current.server, current.currency) != identity:
        raise ValueError("MT5 登录账号已改变或不可读取")
    latest = db.execute("SELECT MAX(time) FROM mt5_deals WHERE account=?", (account,)).fetchone()[0] or 0
    now = datetime.now(timezone.utc)
    since = datetime.fromtimestamp(max(0, latest / 1000 - 300), tz=timezone.utc)
    deals = mt.history_deals_get(since, now)
    if deals is None:
        raise ValueError(f"MT5 历史成交未返回：{mt.last_error()}")
    captured = mt.account_info()
    if captured is None or (captured.login, captured.server, captured.currency) != identity:
        raise ValueError("读取成交期间账号已切换")

    factors = {}
    def symbol_factors(symbol):
        if symbol not in factors:
            info = mt.symbol_info(symbol)
            is_linear = info is not None and info.trade_calc_mode in (0, 2, 3, 4, 5)
            factors[symbol] = (info.trade_contract_size if is_linear else None,
                               1 if is_linear and info.currency_profit == current.currency else None)
        return factors[symbol]

    changed = set()
    raw_cash = []
    orphans = []
    count = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        require_collector_account(db, account, "MT5", identity[1], identity[0], identity[2])
        for record in deals:
            event = record._asdict()
            body = json.dumps(event, ensure_ascii=False)
            prior = db.execute("SELECT position,body FROM mt5_deals WHERE account=? AND ticket=?",
                               (account, record.ticket)).fetchone()
            if prior and prior["body"] == body:
                continue
            count += 1
            db.execute("INSERT OR REPLACE INTO mt5_deals VALUES (?,?,?,?,?)",
                       (account, record.ticket, record.position_id, record.time_msc, body))
            is_trade = record.position_id and record.type in (0, 1)
            if is_trade or is_balanceless_cancellation(event):
                db.execute("DELETE FROM cash WHERE account=? AND ticket=?", (account, "mt5-" + str(record.ticket)))
            if is_trade:
                changed.add(record.position_id)
            elif not is_balanceless_cancellation(event):
                raw_cash.append(deal_cash(event, shift))
            if prior and prior["position"]:
                changed.add(prior["position"])
        for position in changed:
            history = [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM mt5_deals WHERE account=? AND position=? ORDER BY time,ticket", (account, position)
            )]
            legs, unmatched, entry_fees = normalize([record for record in history if record["type"] in (0, 1)], shift, symbol_factors)
            orphans.extend(item["ticket"] for item in unmatched)
            db.execute("DELETE FROM trades WHERE account=? AND position=? AND ticket LIKE 'mt5-%'", (account, str(position)))
            import_records(db, account, "trades", legs)
            db.executemany("DELETE FROM cash WHERE account=? AND ticket=?",
                           ((account, "mt5-entry-" + str(item["ticket"])) for item in history))
            raw_cash.extend(entry_fees)
        import_records(db, account, "cash", raw_cash)
        import_records(db, account, "snapshots", [dict(
            time=utc_text(int(now.timestamp() * 1000), shift), balance=captured.balance,
            equity=captured.equity, credit=captured.credit, floating=captured.profit,
            margin=captured.margin, margin_level=captured.margin_level if captured.margin > 0 else None
        )])
    return count, orphans


def collect_quotes(mt, db, account, identity, shift, symbol, start, stop):
    if start.tzinfo is None or stop.tzinfo is None or start >= stop:
        raise ValueError("报价时间必须带时区，且结束晚于开始")
    if not mt.symbol_select(symbol, True):
        raise ValueError("终端无法读取指定品种")
    limit = stop.astimezone(timezone.utc)
    cursor = start.astimezone(timezone.utc)
    amount = 0
    while cursor < limit:
        end = min(cursor + timedelta(hours=2), limit)
        ticks = mt.copy_ticks_range(symbol, cursor, end, mt.COPY_TICKS_INFO)
        account_info = mt.account_info()
        if account_info is None or (account_info.login, account_info.server, account_info.currency) != identity:
            raise ValueError("读取报价期间账号已切换")
        if ticks is None:
            raise ValueError(f"行情请求失败：{mt.last_error()}")
        with db:
            db.execute("BEGIN IMMEDIATE")
            require_collector_account(db, account, "MT5", identity[1], identity[0], identity[2])
            amount += import_records(db, account, "quotes", (
                dict(symbol=symbol, time=utc_text(int(tick["time_msc"]), shift),
                     bid=float(tick["bid"]), ask=float(tick["ask"]))
                for tick in ticks if tick["bid"] > 0 and tick["ask"] >= tick["bid"]
            ))
        cursor = end
    return amount


def main():
    parser = argparse.ArgumentParser(description="从本机已登录的 MT5 终端只读采集成交历史及快照")
    parser.add_argument("--terminal", required=True, help="明确选择已登录观摩账号的 terminal64.exe")
    parser.add_argument("--login", required=True, type=int, help="需匹配当前终端登录账号")
    parser.add_argument("--server", required=True, help="需匹配当前终端服务器")
    parser.add_argument("--utc-offset-minutes", required=True, type=int,
                        help="确认终端服务器时间相对 UTC 的固定时差，供与导入行情对齐")
    parser.add_argument("--watch", type=int)
    parser.add_argument("--quotes", nargs=3, metavar=("SYMBOL", "FROM", "TO"),
                        help="补齐指定品种的报价，FROM 和 TO 使用带时区的 ISO 8601 时间")
    args = parser.parse_args()
    if not -840 <= args.utc_offset_minutes <= 840:
        parser.error("时差超出允许范围")
    try:
        import MetaTrader5 as mt
    except ImportError:
        parser.exit(2, "当前 Python 缺少官方 MetaTrader5 包。仍可通过工作台导入标准 CSV。\n")
    if not mt.initialize(args.terminal):
        parser.exit(2, f"终端连接失败：{mt.last_error()}\n")
    try:
        info = mt.account_info()
        if info is None or info.login != args.login or info.server != args.server:
            parser.exit(2, "终端当前账号与指定观摩账号不一致。\n")
        shift = timedelta(minutes=args.utc_offset_minutes)
        with closing(connect()) as db:
            setup(db)
            record = find_matching_account(db, "MT5", info.server, info.login)
            if record and record["currency"] != info.currency:
                parser.exit(2, "终端币种与本地账号不一致。\n")
            account = record["id"] if record else upsert_account(
                db, dict(platform="MT5", server=info.server, login=str(info.login), currency=info.currency, leverage=info.leverage),
                collector=True,
            )
            if account is None:
                parser.exit(2, "工作台已移除此账号，请重新添加后再采集。\n")
            identity = info.login, info.server, info.currency
            if args.quotes:
                symbol, start, stop = args.quotes
                count = collect_quotes(mt, db, account, identity, shift, symbol,
                                       datetime.fromisoformat(start), datetime.fromisoformat(stop))
                print(f"处理 {count} 条 Bid / Ask 报价，时间覆盖需核查", flush=True)
                return
            print("开始采集已登录终端的可见成交和账户快照", flush=True)
            while True:
                count, orphans = collect(mt, db, account, identity, shift)
                print(f"更新 {count} 条原始成交，{len(orphans)} 条成交缺少可配对的开仓记录", flush=True)
                if not args.watch:
                    break
                time.sleep(max(1, args.watch))
    finally:
        mt.shutdown()


if __name__ == "__main__":
    main()
