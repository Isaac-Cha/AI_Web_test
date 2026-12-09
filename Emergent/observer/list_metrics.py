from math import fsum
import re

from reports import BalanceLedger, bounds, equity_drawdown, label, ratio, snapshot_floating
from storage import account_data, as_time, day_number, rows


STRATEGIES = {
    "马丁": r"马丁|martingale",
    "网格": r"网格|\bgrid\b",
    "对冲": r"对冲|\bhedg(?:e|ing)\b",
    "震荡": r"震荡|区间|均值回归",
    "趋势／顺势": r"趋势|顺势|趋势跟踪",
    "突破": r"突破|breakout",
    "短线": r"短线|日内|剥头皮|scalp",
    "波段": r"波段|swing",
}


def strategy_tags(account, text):
    combined = f"{account['label']} {text}"
    tags = [name for name, pattern in STRATEGIES.items() if re.search(pattern, combined, re.I)]
    hand = account["manual_trades"]
    ea = account["expert_trades"]
    if not hand and not ea:
        hand = bool(re.search(r"手工|手动|纯人工|人工做|由人工|人工操盘", combined))
        ea = bool(re.search(r"\bEA\b|量化|自动交易|自动运行|永动系统|双引擎", combined, re.I))
        source = "策略描述" if hand or ea or tags else ""
    else:
        source = "终端成交来源"
    mode = "混合" if hand and ea else "手工" if hand else "EA" if ea else "未核实"
    return mode, tags, source


def settled_returns(db, account, cash, snapshots, *, ledger=None, trades=None):
    if trades is None:
        trades = rows(db, "SELECT * FROM trades WHERE account=? ORDER BY opened,ticket", (account["id"],))
    if ledger is None:
        ledger = BalanceLedger(account, trades, cash, snapshots)
    unavailable = dict(day_return=None, week_return=None, month_return=None, annual_return=None,
                       total_return=None, return_source=None, total_return_source=None, return_period_counts={},
                       return_reasons=dict.fromkeys(("day_return", "week_return", "month_return", "annual_return", "total_return"),
                                                    "暂无有效平仓统计区间"))
    if not ledger.realized_times:
        return unavailable
    first = min(ledger.realized_times[0], min((trade["opened"] for trade in trades), default=ledger.realized_times[0]),
                cash[0]["time"] if cash else ledger.realized_times[0],
                snapshots[0]["time"] if snapshots else ledger.realized_times[0])
    last = max(ledger.realized_times[-1], max((trade["opened"] for trade in trades), default=ledger.realized_times[-1]),
               cash[-1]["time"] if cash else ledger.realized_times[-1],
               snapshots[-1]["time"] if snapshots else ledger.realized_times[-1])
    trading_days = {day_number(stamp) for stamp in ledger.realized_times}
    averages, counts, reasons = {}, {}, {}
    for period, field in (("day", "day_return"), ("week", "week_return"), ("month", "month_return"), ("year", "annual_return")):
        returns = []
        for key in sorted({label(day, period) for day in trading_days}):
            start, stop = bounds(key, period)
            if not account["full_history"]:
                start = max(start, first)
            value, _ = ledger.result(start, min(stop, last + 1))
            if value is not None:
                returns.append(value)
        counts[field] = len(returns)
        averages[field] = ratio(fsum(returns), len(returns))
        reasons[field] = (f"{len(returns)} 个有已实现入账且资金基数有效的期间，按算术平均"
                          if returns else "有已实现入账的期间缺少有效资金基数")

    overall, total_reason = ledger.result(first, last + 1)
    total = ratio(fsum(ledger.realized), ledger.initial)
    total_source = "累计已实现净损益／初始资金" if total is not None else total_reason
    reasons["total_return"] = total_source
    return dict(**averages, total_return=total if total is not None else overall,
                return_source=ledger.source, total_return_source=total_source,
                return_reasons=reasons, return_period_counts=counts)


def enrich_account(db, account, published=None):
    mode, tags, evidence = strategy_tags(account, account.pop("strategy_notes", ""))
    account.update(style=mode, strategy_types=tags, tag_source=evidence)
    if published:
        actual = published.pop("sample_loss", None)
        account.update(published)
        if actual is not None and (account["max_loss"] is None or actual >= account["max_loss"]):
            account["max_loss"], account["risk_source"] = actual, "MT4／MT5 终端快照"
        return
    ident = account["id"]
    if not account["closed_count"] and account["equity"] is None:
        account.update(max_drawdown=None, day_return=None, week_return=None, month_return=None,
                       annual_return=None, total_return=None, return_source=None)
        return
    _, trades, cash, snapshots = account_data(db, ident)
    ledger = BalanceLedger(account, trades, cash, snapshots)
    account["balance_source"] = "终端快照" if snapshots else None
    if ledger.events and (not snapshots or ledger.events[-1] > snapshots[-1]["time"]):
        account["balance"] = ledger.amount_at(ledger.events[-1] + 1)
        if account["balance"] is not None:
            account["balance_time"] = as_time(ledger.events[-1])
            account["balance_source"] = ledger.source
    elif not snapshots and ledger.initial is not None:
        account["balance"] = ledger.initial
        account["balance_source"] = ledger.source
    drawdown = equity_drawdown(snapshots, cash)
    account["max_drawdown"] = drawdown["percent"] if drawdown else None
    account["drawdown_source"] = drawdown["source"] if drawdown else None
    actual = max((max(0.0, -value) for item in snapshots if (value := snapshot_floating(item)) is not None),
                 default=None)
    if actual is not None and (account["max_loss"] is None or actual >= account["max_loss"]):
        account["max_loss"], account["risk_source"] = actual, "MT4／MT5 终端快照"
    account.update(settled_returns(db, account, cash, snapshots, ledger=ledger, trades=trades))
