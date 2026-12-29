import json
from bisect import bisect_left
from collections import defaultdict
from datetime import timedelta
from functools import cached_property, lru_cache
from hashlib import sha256
from math import fsum

from risk import RISK_VERSION, cached_analysis, complete_risk_day, make_batches, observed_account, reference_revisions
from storage import DAY, account_data, as_date, as_time, day_number, manual_funding_rows, risk_scan_paused, time_key


def net(trade):
    return fsum(trade[key] or 0.0 for key in ("profit", "commission", "swap", "fee"))


def booked(trade):
    return trade["net_pnl"] - trade["open_cost_booked"]


def ratio(top, bottom):
    return top / bottom if bottom is not None and bottom > 1e-8 else None


def returns_on_initial(initial, net_profit, trading_days):
    total = ratio(net_profit, initial) if net_profit is not None else None
    daily = ratio(total, trading_days) if total is not None else None
    return dict(total_return=total, day_return=daily,
                week_return=daily * 5 if daily is not None else None,
                month_return=daily * 21 if daily is not None else None,
                annual_return=daily * 252 if daily is not None else None)


@lru_cache(maxsize=8192)
def label(day, period):
    dt = as_date(day)
    if period == "week":
        return str(dt - timedelta(days=dt.weekday()))
    if period == "month":
        return dt.strftime("%Y-%m")
    if period == "quarter":
        return f"{dt.year} Q{(dt.month - 1) // 3 + 1}"
    if period == "year":
        return str(dt.year)
    return str(dt)


def bounds(key, period):
    if period == "year":
        first, stop = f"{key}-01-01", f"{int(key)+1}-01-01"
    elif period in ("month", "quarter"):
        if period == "quarter":
            year, quarter = map(int, key.split(" Q"))
            month, step = (quarter - 1) * 3 + 1, 3
        else:
            year, month = map(int, key.split("-"))
            step = 1
        first = f"{year:04d}-{month:02d}-01"
        new_year, new_month = divmod(month + step - 1, 12)
        stop = f"{year+new_year:04d}-{new_month+1:02d}-01"
    else:
        first = key
        return time_key(first), time_key(first) + DAY * (7 if period == "week" else 1)
    return time_key(first), time_key(stop)


def count_streak(values):
    current_count = longest = worst_count = 0
    current_amount = longest_amount = worst_amount = 0.0
    for value in values:
        if value >= -1e-8:
            current_count = 0
            current_amount = 0.0
            continue
        current_count += 1
        current_amount -= value
        if (current_count, current_amount) > (longest, longest_amount):
            longest, longest_amount = current_count, current_amount
        if current_amount > worst_amount:
            worst_amount, worst_count = current_amount, current_count
    return dict(count=longest, amount=longest_amount, worst=worst_amount, worst_count=worst_count)


def split_rows(items, field, period):
    groups = defaultdict(list)
    for item in items:
        value = item[field]
        if value is not None:
            groups[label(day_number(value), period)].append(item)
    return groups


def measures(selected, fees):
    pnl = [t["net_pnl"] for t in selected]
    gains = [p for p in pnl if p > 1e-8]
    losses = [p for p in pnl if p < -1e-8]
    lots = [t["lots"] for t in selected]
    total_lots = fsum(lots)
    gross, lost = fsum(gains), -fsum(losses)
    realized = fsum([booked(t) for t in selected] + [flow["amount"] for flow in fees if flow["kind"] == "trade_fee"])
    timed = [t["closed"] - t["opened"] for t in selected if t["symbol"] != "Archived" and t["closed"] >= t["opened"]]
    under_three_minutes = sum(elapsed < 180_000 for elapsed in timed)
    return dict(count=len(selected), profit=realized, wins=len(gains), losses=len(losses),
                flat=len(selected) - len(gains) - len(losses), gain=gross, loss=lost,
                win_rate=ratio(len(gains), len(selected)), lots=total_lots, lot_min=min(lots, default=None),
                lot_max=max(lots, default=None), factor=ratio(gross, lost), mean_lot=ratio(total_lots, len(lots)),
                trade_gain=max(gains, default=None), trade_loss=min(losses, default=None),
                mean_gain=ratio(gross, len(gains)), mean_loss=ratio(-lost, len(losses)),
                payoff=ratio(ratio(gross, len(gains)), ratio(lost, len(losses))) if gains and losses else None,
                per_lot=ratio(realized, total_lots), buy=sum(t["side"] == "buy" for t in selected),
                sell=sum(t["side"] == "sell" for t in selected),
                duration=ratio(fsum(timed) / 1000, len(timed)),
                under_three_minutes_count=under_three_minutes, timed_closed_count=len(timed),
                under_three_minutes_rate=ratio(under_three_minutes, len(timed)),
                commission=fsum(t["commission"] for t in selected),
                swap=fsum(t["swap"] for t in selected), fees=fsum(t["fee"] for t in selected),
                separate_fees=fsum(c["amount"] for c in fees if c["kind"] == "trade_fee"))


def flow_metrics(cash):
    return dict(deposit=fsum(c["amount"] for c in cash if c["kind"] == "deposit"),
                withdrawal=-fsum(c["amount"] for c in cash if c["kind"] == "withdrawal"),
                deposit_count=sum(c["kind"] == "deposit" for c in cash),
                withdrawal_count=sum(c["kind"] == "withdrawal" for c in cash),
                unresolved=sum(c["kind"] == "unknown" for c in cash),
                unresolved_amount=fsum(c["amount"] for c in cash if c["kind"] == "unknown"),
                credit=fsum(c["amount"] for c in cash if c["kind"] == "credit"),
                adjustment=fsum(c["amount"] for c in cash if c["kind"] in ("bonus", "adjustment", "rebate")))


def margin_metrics(snapshots):
    samples = [(s, snapshot_margin(s)) for s in snapshots]
    margin = [amount for _, amount in samples if amount is not None]
    ratios = [ratio(amount, s["equity"]) for s, amount in samples if amount is not None and s["equity"] > 0]
    levels = [s["margin_level"] / 100 if s["margin_level"] is not None else s["equity"] / amount
              for s, amount in samples if (amount is not None and amount > 0)
              or (amount is None and s["margin_level"] is not None and s["margin_level"] > 0)]
    return dict(max_margin=max(margin, default=None), max_used=max(ratios, default=None), min_margin=min(levels, default=None),
                margin_level_source="终端保证金快照" if levels else None,
                min_equity=min((s["equity"] for s in snapshots), default=None),
                max_floating=max((max(0, value) for s in snapshots if (value := snapshot_floating(s)) is not None), default=None))


def snapshot_floating(snapshot):
    if snapshot["floating"] is not None:
        return snapshot["floating"]
    if snapshot["credit"] is not None:
        return fsum((snapshot["equity"], -snapshot["balance"], -snapshot["credit"]))
    return None


def snapshot_margin(snapshot):
    if snapshot["margin"] is not None:
        return snapshot["margin"]
    if snapshot["margin_level"] and snapshot["margin_level"] > 0 and snapshot["equity"] > 0:
        return snapshot["equity"] * 100 / snapshot["margin_level"]
    return None


def cash_return(previous, end, cash, first, stop):
    if previous is None or end is None or end["time"] <= previous["time"]:
        return None, None, "缺少期界净值"
    if previous["time"] < first - DAY or end["time"] < stop - DAY:
        return None, None, "期界净值覆盖不足"
    if any(c["kind"] in ("unknown", "credit") for c in cash) or previous["credit"] or end["credit"]:
        return None, None, "信用或流水待核实"
    first_value, last_value = previous["equity"], end["equity"]
    flows = [c for c in cash if c["kind"] in ("deposit", "withdrawal", "adjustment", "bonus", "rebate")]
    if any(not previous["time"] <= c["time"] <= end["time"] for c in flows):
        return None, None, "资金流水晚于末次净值"
    duration = end["time"] - previous["time"]
    amount = fsum([last_value, -first_value] + [-c["amount"] for c in flows])
    weight = fsum([first_value] + [(end["time"] - c["time"]) / duration * c["amount"] for c in flows])
    value = ratio(amount, weight) if first_value > 0 else None
    method = "Modified Dietz 估算" if flows else "期界快照"
    return amount, value, method if value is not None else "有效净值基数不足"


def booked_period_return(profit, opening, cash, first, stop):
    if opening is None or stop <= first:
        return None, "缺少期初余额"
    movements = [flow["amount"] * (stop - flow["time"]) / (stop - first) for flow in cash
                 if flow["kind"] not in ("trade_fee", "credit")]
    result = ratio(profit, fsum([opening, *movements]))
    method = "已实现损益／加权资金" if movements else "已实现损益／期初余额"
    if any(flow["kind"] == "unknown" for flow in cash):
        method += "（含用途未识别的余额变动）"
    return result, method if result is not None else "有效资金基数不足"


class BalanceLedger:
    def __init__(self, account, trades, cash, snapshots, *, manual_initial=None):
        realized = defaultdict(float)
        for trade in trades:
            if trade["closed"] is not None:
                realized[trade["closed"]] += net(trade) - trade["open_cost_booked"]
        for flow in cash:
            if flow["kind"] == "trade_fee":
                realized[flow["time"]] += flow["amount"]
        self.realized_times = sorted(realized)
        self.realized = [realized[stamp] for stamp in self.realized_times]
        deposits = [flow for flow in cash if flow["kind"] == "deposit"]
        self.seed = next((flow for flow in deposits if "raw_kind" in flow), deposits[0] if deposits else None)
        first_snapshot = snapshots[0] if snapshots else None
        if self.seed and first_snapshot and first_snapshot["time"] < self.seed["time"]:
            self.seed = None
        changes = defaultdict(float, realized)
        for flow in cash:
            if flow is not self.seed and flow["kind"] not in ("credit", "trade_fee"):
                changes[flow["time"]] += flow["amount"]
        self.events = sorted(changes)
        self.cumulative = [0.0]
        for stamp in self.events:
            self.cumulative.append(fsum((self.cumulative[-1], changes[stamp])))
        self.cash = [flow for flow in cash if flow is not self.seed]
        self.cash_times = [flow["time"] for flow in self.cash]
        self.initial = None
        self.source = None
        if self.seed:
            before = bisect_left(self.realized_times, self.seed["time"])
            self.initial = self.seed["amount"] - fsum(self.realized[:before])
            self.source = "首笔入金扣除之前已实现损益" if before else "首笔已识别入金"
        elif first_snapshot:
            change = self.cumulative[bisect_left(self.events, first_snapshot["time"] + 1)]
            self.initial = first_snapshot["balance"] - change
            self.source = "最早终端余额按账本回推"
        elif account["opening"] is not None:
            self.initial, self.source = account["opening"], "已保存期初余额"
        elif manual_initial:
            self.initial, self.source = manual_initial["amount"], "手动补录初始资金"

    def amount_at(self, stamp):
        return None if self.initial is None else fsum((self.initial, self.cumulative[bisect_left(self.events, stamp)]))

    @cached_property
    def profit_curve(self):
        daily = defaultdict(list)
        for stamp, profit in zip(self.realized_times, self.realized):
            daily[day_number(stamp)].append(profit)
        if not daily:
            return []
        first, last = min(daily), max(daily)
        curve = [(as_time(first * DAY), 0.0)]
        cumulative = 0.0
        for day in range(first, last + 1):
            date = as_date(day)
            if date.weekday() < 5 or day in daily:
                cumulative = fsum((cumulative, *daily.get(day, ())))
                curve.append((str(date), cumulative))
        return curve

    def result(self, first, stop, profit=None):
        if profit is None:
            begin = bisect_left(self.realized_times, first)
            end = bisect_left(self.realized_times, stop)
            profit = fsum(self.realized[begin:end])
        begin = bisect_left(self.cash_times, first)
        end = bisect_left(self.cash_times, stop)
        return booked_period_return(profit, self.amount_at(first), self.cash[begin:end], first, stop)


def rule_evidence(batches):
    layers = adverse = martingale = 0
    examples = []
    for batch in batches:
        members = sorted(batch.trades, key=lambda t: t["opened"])
        sign = 1 if batch.side == "buy" else -1
        for previous, trade in zip(members, members[1:]):
            if trade["opened"] <= previous["opened"] or (previous["closed"] is not None and previous["closed"] <= trade["opened"]):
                continue
            layers += 1
            distance = (trade["entry"] - previous["entry"]) * sign
            if distance < 0:
                adverse += 1
                if trade["lots"] > previous["lots"] + 1e-8:
                    martingale += 1
                    if len(examples) < 15:
                        examples.append(dict(symbol=batch.symbol, ticket=trade["ticket"], previous=previous["ticket"],
                                             time=as_time(trade["opened"]), adverse=True, price_change=distance,
                                             enlarged=True, multiple=trade["lots"] / previous["lots"]))
    return dict(layers=layers, adverse=adverse, increased=martingale,
                examples=examples, status="有逆向加仓并放量样本" if martingale else "暂无可核实的逆向放量样本")


def balance_drawdown(points):
    top = None
    peak, amount, rate, cash_at, percentage_at = None, None, None, None, None
    for timestamp, value in points:
        if top is None or value > top:
            top, peak = value, timestamp
        if amount is None or top - value > amount:
            amount, cash_at = top - value, (peak, timestamp)
        candidate = ratio(top - value, top)
        if candidate is not None and (rate is None or candidate > rate):
            rate, percentage_at = candidate, (peak, timestamp)
    return dict(amount=amount, percent=rate, amount_times=cash_at, percent_times=percentage_at)


def equity_drawdown(snapshots, cash):
    if len(snapshots) < 2 or any(item["credit"] for item in snapshots):
        return None
    first, last = snapshots[0]["time"], snapshots[-1]["time"]
    flows = [item for item in cash if first < item["time"] <= last and item["kind"] != "trade_fee"]
    if any(item["kind"] in ("unknown", "credit") for item in flows):
        return None
    money_curve, index_curve = [], []
    offset, flow_index, index = 0.0, 0, 100.0
    valid_index = True
    previous = None
    for snap in snapshots:
        current_flows = []
        while flow_index < len(flows) and flows[flow_index]["time"] <= snap["time"]:
            flow = flows[flow_index]
            offset += flow["amount"]
            current_flows.append(flow)
            flow_index += 1
        stamp = as_time(snap["time"])
        money_curve.append((stamp, snap["equity"] - offset))
        if previous is not None and valid_index:
            length = snap["time"] - previous["time"]
            denominator = previous["equity"] + fsum(
                flow["amount"] * (snap["time"] - flow["time"]) / length for flow in current_flows)
            adjusted = snap["equity"] - previous["equity"] - fsum(flow["amount"] for flow in current_flows)
            valid_index = denominator > 0 and previous["equity"] > 0 and adjusted >= -denominator
            if valid_index:
                index *= 1 + adjusted / denominator
        index_curve.append((stamp, index))
        previous = snap
    amount = balance_drawdown(money_curve)
    percentage = balance_drawdown(index_curve) if valid_index else {}
    return dict(amount=amount["amount"], amount_times=amount["amount_times"],
                percent=percentage.get("percent"), percent_times=percentage.get("percent_times"),
                source="快照区间资金变动采用 Dietz 估算" if flows else "净值快照")



READ_SAVED_RISK = object()


def report(db, account_id, period, *, scan=False, manual_scan=False, candidate_count=5, seconds=3,
           progress=None, risk_snapshot=READ_SAVED_RISK, inputs=None, ledger=None, changed_days=None):
    paused = risk_scan_paused(db)
    scan = risk_snapshot is READ_SAVED_RISK and (manual_scan or (scan and not paused))
    account, trades, cash, snapshots = inputs if inputs is not None else account_data(db, account_id)
    manual = manual_funding_rows(db, account_id)
    manual_initial = next((entry for entry in manual if entry["kind"] == "initial"), None)
    description = db.execute("SELECT * FROM strategy_descriptions WHERE account=?", (account_id,)).fetchone()
    strategy = dict(description) if description else None
    closed = sorted((t for t in trades if t["closed"] is not None), key=lambda t: (t["closed"], t["ticket"]))
    for trade in closed:
        trade["net_pnl"] = net(trade)
    active = [t for t in trades if t["closed"] is None]
    live = db.execute("SELECT time,body FROM public_position_snapshots WHERE account=?", (account_id,)).fetchone()
    current_positions = json.loads(live["body"]) if live else active
    position_time = as_time(live["time"]) if live else None
    raw_dates = ([t["opened"] for t in trades] + [t["closed"] for t in closed]
                 + [c["time"] for c in cash] + [s["time"] for s in snapshots])
    if not raw_dates:
        return dict(account=account, empty=True, strategy=strategy, manual_funding=manual, risk_paused=paused)
    dates = min(raw_dates), max(raw_dates)
    if ledger is None:
        ledger = BalanceLedger(account, trades, cash, snapshots, manual_initial=manual_initial)
    first_day, last_day = map(day_number, dates)
    saved = None if risk_snapshot is not READ_SAVED_RISK else db.execute("""SELECT s.source,s.body,s.track_live_revision,s.revision=d.revision AS current
                        FROM saved_risks s LEFT JOIN data_revisions d ON d.account=s.account
                        WHERE s.account=? AND s.candidates=? AND s.seconds=?
                        AND (? OR s.track_live_revision=0 OR s.revision=d.revision)""",
                       (account_id, candidate_count, seconds, paused or manual_scan)).fetchone()
    risk = risk_snapshot if risk_snapshot is not READ_SAVED_RISK else json.loads(saved["body"]) if saved else None
    previous = None
    retained_days = []
    target_days = None
    versions = reference_revisions(db, account_id) if scan else []
    risk_inputs = None
    if manual_scan:
        digest = sha256()
        digest.update(repr((account["currency"], account["label"], strategy)).encode())
        for trade in trades:
            digest.update(repr(tuple(trade.get(key) for key in (
                "ticket", "position", "symbol", "side", "opened", "closed", "lots", "entry", "exit",
                "profit", "contract", "conversion", "origin",
            ))).encode())
        risk_inputs = digest.hexdigest()
        dirty_days = {row[0] for row in db.execute("SELECT day FROM risk_dirty_days WHERE account=?", (account_id,))}
        dirty = {str(as_date(day)) for day in dirty_days}
        exact_cache = (saved and saved["current"] and saved["track_live_revision"] and
                       risk.get("version") == RISK_VERSION and risk.get("input_signature") == risk_inputs and
                       risk.get("reference_revisions") == versions and not risk.get("retryable") and not dirty)
        if changed_days and saved and risk.get("days"):
            # On the migrated tenant, a terminal may replay years of identical orders.
            # Reprice actual position changes. Preserve previous estimates, including
            # days where the original source is no longer on the hosted quote server.
            target_days = changed_days(db, account_id, last_day)
            retained_days = [d for d in risk["days"] if day_number(time_key(d["date"])) not in target_days]
            saved = risk = None
        elif exact_cache:
            risk["window"] = [first_day, last_day]
        else:
            if saved and saved["track_live_revision"] and (
                risk.get("input_signature") == risk_inputs or saved["current"] and risk.get("version") == 6
            ):
                previous = dict(risk, days=[day for day in risk["days"] if day["date"] not in dirty
                                           and (not active or day["date"] != str(as_date(last_day)))])
                if (dirty and not active and risk.get("version") == RISK_VERSION and not risk.get("retryable")
                        and risk.get("reference_revisions") == versions and risk.get("window") == [first_day, last_day]):
                    target_days = dirty_days
                    retained_days = previous["days"]
                    previous = None
            saved = risk = None
    elif saved and saved["track_live_revision"] and scan and (
            risk.get("version") != RISK_VERSION or risk.get("reference_revisions", []) != versions):
        previous = risk
        if risk.get("version") == RISK_VERSION and previous["days"] and all(
                complete_risk_day(day) or not day.get("candidates") for day in previous["days"]):
            risk.update(reference_revisions=versions)
        else:
            saved = risk = None
    if risk is None and scan:
        scope = db.execute("""SELECT json_extract(body, '$.all_batches') FROM saved_risks
                              WHERE account=? AND candidates=? AND seconds=?""",
                           (account_id, candidate_count, seconds)).fetchone()
        risk = cached_analysis(db, account_id, trades, first_day, last_day, count=candidate_count, seconds=seconds,
                               versions=versions, previous=previous, target_days=target_days,
                               verify_all_batches=bool(scope and scope[0]),
                               use_cache=not manual_scan, progress=progress)
        if retained_days:
            risk["days"] = sorted(retained_days + risk["days"], key=lambda day: day["date"])
            sources = {day["quote_source"] for day in risk["days"] if day.get("quote_source")}
            risk["source"] = "、".join(sorted(sources)) or None
        if risk_inputs:
            risk["input_signature"] = risk_inputs
            risk["window"] = [first_day, last_day]
    if risk is not None and saved:
        if not saved["track_live_revision"] or "source" not in risk:
            risk["source"] = saved["source"]
        if not saved["track_live_revision"]:
            live_samples = observed_account(db, account_id, first_day * DAY, (last_day + 1) * DAY)
            reference = {day["date"]: day for day in risk["days"]}
            for key, day in reference.items():
                sample = live_samples.get(day_number(time_key(key)))
                day["account_sample"] = sample[0] if sample else None
                day["account_at"] = as_time(sample[1]) if sample else None
                day["quote_source"] = risk["source"]
            earliest_quote = db.execute("SELECT MIN(time) FROM quotes WHERE account=?", (account_id,)).fetchone()[0]
            finished_day = day_number(snapshots[-1]["time"]) - 1 if snapshots else first_day - 1
            if not paused and earliest_quote is not None and day_number(earliest_quote) <= finished_day:
                local = cached_analysis(db, account_id, trades, day_number(earliest_quote), finished_day,
                                        count=candidate_count, seconds=seconds)
                for day in local["days"]:
                    if day["batch"] and day["quote_coverage"]:
                        day["quote_source"] = "MT4 同品种实时报价采样"
                        reference[day["date"]] = day
            risk["days"] = [reference[key] for key in sorted(reference)]
    trade_groups = split_rows(closed, "closed", period)
    cash_groups = split_rows(cash, "time", period)
    snapshot_groups = split_rows(snapshots, "time", period)
    risk_groups = defaultdict(list)
    if risk:
        for row in risk["days"]:
            risk_groups[label(day_number(time_key(row["date"])), period)].append(row)
    keys = sorted(set(trade_groups) | set(cash_groups) | set(snapshot_groups) | set(risk_groups) |
                  {label(first_day, period), label(last_day, period)})
    snapshot_times = [s["time"] for s in snapshots]
    opened = min((t["opened"] for t in trades), default=None)
    latest_snapshot = snapshots[-1] if snapshots else None
    balances = []
    if ledger.initial is not None:
        balances.append((as_time(dates[0]), ledger.initial))
        balances.extend((str(as_date(day)), ledger.amount_at((day + 1) * DAY))
                        for day in range(first_day, last_day + 1) if as_date(day).weekday() < 5 or day == last_day)

    def risk_point(event):
        if not event or not event["batch"]["at"]:
            return None, None
        batch = event["batch"]
        stamp = time_key(batch["at"])
        balance = ledger.amount_at(stamp + 1)
        return balance, ratio(batch["value"], balance)

    def risk_margin(event):
        if not event or risk.get("mode") != "portfolio":
            return None
        batch = event["batch"]
        if not batch["at"]:
            return None
        stamp = time_key(batch["at"])
        index = bisect_left(snapshot_times, stamp)
        if index == len(snapshots) or snapshot_times[index] != stamp:
            return None
        sample = snapshots[index]
        margin = snapshot_margin(sample)
        balance, _ = risk_point(event)
        if margin and margin > 0 and balance is not None:
            equity = balance + (sample["credit"] or 0) + batch["floating"]
            return equity / margin
        return None

    entries = []
    for key in keys:
        first, stop = bounds(key, period)
        previous_i = bisect_left(snapshot_times, first) - 1
        end_i = bisect_left(snapshot_times, stop) - 1
        previous = snapshots[previous_i] if previous_i >= 0 else None
        end = snapshots[end_i] if end_i >= 0 and snapshots[end_i]["time"] >= first else None
        period_trades = trade_groups[key]
        flows = cash_groups[key]
        row = measures(period_trades, flows)
        row.update(flow_metrics(flows), date=key, **margin_metrics(snapshot_groups[key]))
        row["opening_balance"] = ledger.amount_at(first)
        row["balance"] = ledger.amount_at(stop)
        row["balance_source"] = ledger.source
        row["opening_deposit"] = ledger.seed["amount"] if ledger.seed and first <= ledger.seed["time"] < stop else 0.0
        return_first = max(first, dates[0]) if not account["full_history"] else first
        return_stop = min(stop, dates[1] + 1)
        row["booked_return"], row["booked_return_method"] = ledger.result(return_first, return_stop, row["profit"])
        if row["booked_return"] is not None and (return_first != first or return_stop != stop):
            row["booked_return_method"] += " · 可见区间"
        row["net_value"], row["return"], row["return_method"] = cash_return(previous, end, flows, first, stop)
        floating_samples = [(s["balance"], floating) for s in snapshot_groups[key]
                            if (floating := snapshot_floating(s)) is not None]
        row["sample_loss"] = max((max(0.0, -floating) for _, floating in floating_samples), default=None)
        row["sample_rate"] = max((max(0.0, -floating) / balance for balance, floating in floating_samples
                                  if balance > 1e-8), default=None)
        results = risk_groups[key]
        best = max((d for d in results if d["batch"]), key=lambda d: d["batch"]["value"], default=None)
        row["daily_loss"] = best["batch"]["value"] if best else None
        row["daily_loss_date"] = best["date"] if best else None
        row["daily_loss_precision"] = best.get("precision") or "tick" if best else None
        row["daily_loss_partial"] = bool(best and (best.get("quote_coverage") is False or any(
            day.get("candidates") and (not day["batch"] or day.get("quote_coverage") is False) for day in results
        )))
        row["daily_loss_note"] = " · ".join(filter(None, (best["date"], best.get("quote_source") or risk.get("source"),
                                                          best["status"], "按现有报价估值" if best.get("quote_coverage") is False else None)
                                                   )) if best else results[0]["status"] if results else None
        row["daily_loss_balance"], row["daily_loss_rate"] = risk_point(best)
        for event in results:
            if event["batch"] and (level := risk_margin(event)) is not None and (
                row["min_margin"] is None or level < row["min_margin"]
            ):
                row.update(min_margin=level, margin_level_source="同一时点保证金快照与重建净值")
        entries.append(row)
    summary = measures(closed, cash)
    summary.update(flow_metrics(cash), **margin_metrics(snapshots))
    summary["symbols"] = len({t["symbol"] for t in trades})
    summary["trade_days"] = len({day_number(t["closed"]) for t in closed})
    summary["frequency"] = ratio(summary["count"], summary["trade_days"])
    days = {period: len({label(day_number(t["closed"]), period) for t in closed}) for period in ("day", "week", "month")}
    summary["averages"] = {period: dict(lots=ratio(summary["lots"], size), profit=ratio(summary["profit"], size), count=size)
                           for period, size in days.items()}
    verified_deposits = [c for c in cash if c["kind"] == "deposit"]
    summary["first_deposit"] = verified_deposits[0]["amount"] if verified_deposits else None
    summary.update(initial=ledger.initial, initial_source=ledger.source)
    summary.update(returns_on_initial(ledger.initial, summary["profit"], summary["trade_days"]))
    summary["first"] = as_time(dates[0])
    summary["last"] = as_time(dates[1])
    summary["history_start"] = as_time(opened) if opened is not None else None
    summary["snapshot_count"] = len(snapshots)
    summary["after_open"] = flow_metrics([c for c in cash if opened is not None and c["time"] >= opened])
    summary["origins"] = {origin: dict(count=len(subset), profit=fsum(t["net_pnl"] for t in subset))
                          for origin in ("expert", "manual", "unknown")
                          for subset in [[t for t in closed if (t["origin"] if t["origin"] in ("expert", "manual") else "unknown") == origin]]}
    full = defaultdict(list)
    for trade in trades:
        full[trade["position"], trade["symbol"], trade["side"]].append(trade)
    completed = sorted((g for g in full.values() if all(t["closed"] is not None for t in g)),
                       key=lambda g: max((t["closed"], t["ticket"]) for t in g))
    summary["complete_positions"] = len(completed)
    summary["position_streak"] = count_streak(fsum(t["net_pnl"] for t in group) for group in completed)
    batches = make_batches(trades, seconds)
    closed_batches = sorted((b for b in batches if b.trades[0]["closed"] is not None),
                            key=lambda b: max(t["closed"] for t in b.trades))
    summary["batch_streak"] = count_streak(fsum(t["net_pnl"] for t in b.trades) for b in closed_batches)
    summary["balance_dd"] = balance_drawdown(balances)
    summary["equity_dd"] = equity_drawdown(snapshots, cash)
    summary["sample_loss"] = max((row["sample_loss"] for row in entries if row["sample_loss"] is not None), default=None)
    if len(snapshots) >= 2:
        first_snapshot, last_snapshot = snapshots[0], snapshots[-1]
        window = [flow for flow in cash if first_snapshot["time"] < flow["time"] <= last_snapshot["time"]]
        _, summary["equity_return"], summary["equity_return_method"] = cash_return(
            first_snapshot, last_snapshot, window, first_snapshot["time"], last_snapshot["time"])
        summary["equity_return_window"] = [as_time(first_snapshot["time"]), as_time(last_snapshot["time"])]
    else:
        summary.update(equity_return=None, equity_return_method="至少需要两条净值快照")
    summary["all_batches"] = max((r for r in (risk or {}).get("days", []) if r["batch"]), key=lambda r: r["batch"]["value"], default=None)
    summary["period_end_balance"] = entries[-1]["balance"]
    recent_snapshot = latest_snapshot and (not ledger.events or latest_snapshot["time"] >= ledger.events[-1])
    summary["balance"] = latest_snapshot["balance"] if recent_snapshot else summary["period_end_balance"]
    summary["balance_source"] = "终端快照" if recent_snapshot else ledger.source
    summary["balance_time"] = (as_time(latest_snapshot["time"] if recent_snapshot else dates[1])
                               if summary["balance"] is not None else None)
    summary["equity"] = snapshots[-1]["equity"] if snapshots else None
    summary["current_float"] = snapshot_floating(snapshots[-1]) if snapshots else None
    summary["current_float_source"] = "终端快照" if summary["current_float"] is not None else None
    current_float = summary["current_float"]
    if current_float is None and live:
        current_float = fsum(item["floating"] for item in current_positions)
        summary.update(current_float=current_float, current_float_source="终端持仓明细")
    total_profit = summary["profit"] + current_float if current_float is not None else (
        summary["profit"] if not current_positions else None)
    displayed_lots = [item["lots"] for item in current_positions]
    if summary["lot_min"] is not None:
        displayed_lots.extend((summary["lot_min"], summary["lot_max"]))
    summary["display_total"] = dict(count=summary["count"] + len(current_positions),
                                    lots=fsum([summary["lots"]] + [item["lots"] for item in current_positions]),
                                    lot_min=min(displayed_lots, default=None), lot_max=max(displayed_lots, default=None),
                                    profit=total_profit, includes_floating=current_float is not None,
                                    rate=ratio(total_profit, ledger.initial) if total_profit is not None else None)
    summary["opening_balance"] = ledger.initial
    summary["booked_return"] = summary["total_return"]
    summary["booked_return_method"] = "已实现净损益 ÷ 初始资金" if summary["booked_return"] is not None else "缺少有效初始资金"
    floating_losses = [value for value in (summary["sample_loss"],
                       summary["all_batches"]["batch"]["value"] if summary["all_batches"] else None)
                       if value is not None]
    summary["max_loss_rate"] = ratio(max(floating_losses), ledger.initial) if floating_losses else None
    if total_profit is not None and summary["display_total"]["rate"] is None:
        summary["display_total"]["rate"], _ = ledger.result(dates[0], dates[1] + 1, total_profit)
    summary["daily_loss_balance"], summary["daily_loss_rate"] = risk_point(summary["all_batches"])
    minimum = min((row for row in entries if row["min_margin"] is not None), key=lambda row: row["min_margin"], default=None)
    if minimum:
        summary.update(min_margin=minimum["min_margin"], margin_level_source=minimum["margin_level_source"])
    summary["balance_basis"] = ledger.source
    summary["reconciliation"] = latest_snapshot["balance"] - ledger.amount_at(latest_snapshot["time"] + 1) if ledger.initial is not None and latest_snapshot else None
    review = db.execute("SELECT * FROM account_reviews WHERE account=?", (account_id,)).fetchone()
    bars = [dict(row) for row in db.execute("""SELECT symbol,COUNT(*) AS count,MIN(time) AS first,MAX(time) AS last
                                           FROM mt4_bars WHERE account=? GROUP BY symbol""", (account_id,))]
    for bar in bars:
        bar["first"], bar["last"] = as_time(bar["first"]), as_time(bar["last"])
    summary["spreads"] = [
        dict(symbol=row["symbol"], time=as_time(row["time"]), bid=row["bid"], ask=row["ask"],
             points=round((row["ask"] - row["bid"]) / row["point"], 6))
        for row in db.execute("""SELECT s.symbol,s.time,s.bid,s.ask,s.point FROM spread_snapshots s
            WHERE s.account=? AND s.time=(SELECT MAX(q.time) FROM spread_snapshots q
            WHERE q.account=s.account AND q.symbol=s.symbol) ORDER BY s.symbol""", (account_id,))
    ]
    reported_symbols = {spread["symbol"] for spread in summary["spreads"]}
    summary["spreads"].extend(
        dict(symbol=row["symbol"], points=row["points"], recorded=row["recorded"], source="手工录入")
        for row in db.execute("SELECT symbol,points,recorded FROM manual_spreads WHERE account=? ORDER BY symbol", (account_id,))
        if row["symbol"] not in reported_symbols
    )
    terminal_funding = [dict(ticket=flow["ticket"], time=as_time(flow["time"]), amount=flow["amount"],
                             kind=flow["kind"], raw_kind=flow["raw_kind"], comment=flow["comment"],
                             source=flow["classification_source"], terminal_balance=bool(flow.get("terminal_balance")))
                        for flow in reversed(cash) if "raw_kind" in flow and flow["kind"] != "trade_fee"]
    return dict(account=account, summary=summary, periods=entries[::-1], risk=risk, risk_paused=paused,
                review=dict(review) if review else None, mt4_bars=bars, strategy=strategy, manual_funding=manual,
                terminal_funding=terminal_funding,
                evidence=rule_evidence(batches), active_count=len(current_positions),
                active_as_of=position_time, active_source="终端持仓快照" if live else "已导入持仓记录" if current_positions else None,
                active=[dict(symbol=t["symbol"], side=t["side"], lots=t["lots"], entry=t["entry"], ticket=t["ticket"],
                             opened=as_time(t["opened"]), floating=t["floating"]) for t in current_positions[:500]],
                balances=balances, profit_curve=ledger.profit_curve)
