"""Publish a read-only snapshot of selected, reviewed account analyses."""

import argparse
from contextlib import closing
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from list_metrics import strategy_tags
from report_jobs import PERIODS


LIST_FIELDS = ("trade_days", "net_profit", "day_return", "week_return", "month_return",
               "annual_return", "total_return", "max_drawdown", "balance", "balance_source", "max_loss")
SUMMARY_FIELDS = ("balance", "initial", "profit", "win_rate", "under_three_minutes_rate", "deposit", "deposit_count",
                  "withdrawal", "withdrawal_count", "count", "lots", "lot_min", "lot_max", "mean_lot", "factor",
                  "payoff", "duration", "trade_days", "trade_gain", "trade_loss", "reconciliation",
                  "first_deposit", "equity", "booked_return", "unresolved", "unresolved_amount",
                  "gain", "loss", "per_lot", "mean_gain", "mean_loss", "min_equity", "max_floating",
                  "max_margin", "max_used", "min_margin", "current_float", "complete_positions", "wins", "losses",
                  "frequency", "buy", "sell", "symbols", "separate_fees", "under_three_minutes_count",
                  "timed_closed_count")
PERIOD_FIELDS = ("date", "count", "lots", "profit", "booked_return", "deposit", "withdrawal",
                 "balance", "daily_loss", "daily_loss_rate", "daily_loss_precision", "daily_loss_partial")


def pick(data, fields):
    return {key: data[key] for key in fields if key in data}


def has_value(value):
    try:
        return abs(float(value or 0)) > 1e-9
    except (TypeError, ValueError):
        return False


def project_report(report, public_account, period=None):
    summary = report.get("summary") or {}
    visible = pick(summary, SUMMARY_FIELDS)
    for key, fields in (("equity_dd", ("percent", "amount")), ("balance_dd", ("percent",)),
                        ("position_streak", ("count", "amount", "worst")), ("batch_streak", ("worst",)),
                        ("after_open", ("deposit", "withdrawal"))):
        if group := summary.get(key):
            visible[key] = pick(group, fields)
    for key, categories, fields in (("averages", ("day", "week", "month"), ("lots", "profit")),
                                    ("origins", ("manual", "expert", "unknown"), ("count", "profit"))):
        if group := summary.get(key):
            visible[key] = {category: pick(group[category], fields) for category in categories if category in group}
    if "spreads" in summary:
        visible["spreads"] = [pick(quote, ("symbol", "points", "bid", "ask", "time", "recorded"))
                              for quote in summary["spreads"]]
    risk = summary.get("all_batches") or {}
    if batch := risk.get("batch"):
        visible["all_batches"] = {**pick(risk, ("precision", "quote_coverage")), "batch": pick(batch, ("value",))}
    period_rows = []
    for row in report.get("periods", []):
        if period == "day" and not any(has_value(row.get(key)) for key in ("profit", "deposit", "withdrawal")):
            continue
        period_rows.append(pick(row, PERIOD_FIELDS))
    account = {**public_account, **pick(report.get("account") or {}, ("leverage",))}
    return {"account": account, "summary": visible, "periods": period_rows,
            "profit_curve": report.get("profit_curve", [])}


def clean_assessment(review, logins):
    text_fields = ("thesis", "strengths", "weaknesses", "conclusion", "coverage")
    assessment = pick(review, ("score", "scores", "updated", *text_fields))
    logins = sorted(set(filter(None, logins)), key=len, reverse=True)
    pattern = re.compile(r"(?<!\d)(?:" + "|".join(map(re.escape, logins)) + r")(?!\d)") if logins else None
    for key in text_fields:
        if key not in assessment:
            continue
        value = re.sub(r"https?://\S+", "[链接已省略]", assessment[key])
        value = re.sub(r"(票号\s*[#：:]?\s*)\d+", r"\1[已省略]", value)
        assessment[key] = pattern.sub("[账号已省略]", value) if pattern else value
    return assessment


def account_list_fields(metadata, day, review=None, existing=None):
    day = day or {}
    existing = existing or {}
    summary = day.get("summary") or {}
    metrics = day.get("list_statistics") or existing
    values = pick(metrics, LIST_FIELDS)
    for key, source in (("balance", "balance"), ("net_profit", "profit"), ("trade_days", "trade_days")):
        if key not in values and source in summary:
            values[key] = summary[source]
    equity = summary.get("equity_dd") or {}
    if "max_drawdown" not in values and "percent" in equity:
        values["max_drawdown"] = equity["percent"]
    batch = (summary.get("all_batches") or {}).get("batch") or {}
    loss = max((v for v in (metrics.get("sample_loss"), batch.get("value"), values.get("max_loss"))
                if v is not None), default=None)
    values["max_loss"] = loss
    origins = summary.get("origins") or {}
    mode, tags, _ = strategy_tags(dict(
        label=metadata["label"], manual_trades=origins.get("manual", {}).get("count", 0),
        expert_trades=origins.get("expert", {}).get("count", 0),
    ), (review or {}).get("thesis") or "")
    return {"statistics": values, "style": mode, "strategy_types": tags}


def published_list_fields(entry):
    account = entry["account"]
    day = entry["reports"]["day"]
    if not day.get("summary") and not account.get("statistics"):
        return account
    existing = account.get("statistics") or {}
    fields = account_list_fields(account, day, entry.get("review"), existing)
    fields["statistics"].update(pick(existing, LIST_FIELDS))
    return {**account, **fields, **pick(account, ("style", "strategy_types"))}


def public_entry(metadata, reports, review, *, strategy=False):
    day = reports["day"]
    return {"account": {**metadata, **account_list_fields(metadata, day, review),
                        "profit_curve_thumbnail": day.get("profit_curve_thumbnail"),
                        "score": review["score"] if review else None},
            "reports": {period: project_report(reports[period], metadata, period) for period in PERIODS},
            "review": review, "ea_strategy": strategy}


def make_catalog(path, ids, strategy_ids=()):
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("请明确指定一组不重复的已评估账号")
    if not set(strategy_ids) <= set(ids):
        raise ValueError("EA 策略必须来自所选公开账号")
    result = []
    with closing(sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        logins = [row["login"] for row in db.execute("SELECT login FROM accounts") if row["login"]]
        for ident in ids:
            account = db.execute("SELECT id,label,platform,account_type,currency FROM accounts WHERE id=?", (ident,)).fetchone()
            review = db.execute("SELECT score,thesis,strengths,weaknesses,conclusion,updated FROM account_reviews WHERE account=?",
                                (ident,)).fetchone()
            stored = {row["period"]: json.loads(row["body"]) for row in db.execute(
                "SELECT period,body FROM report_cache WHERE account=? AND signature LIKE 'job:%'", (ident,)
            )}
            if not account or not review or not all(period in stored for period in PERIODS):
                raise ValueError(f"账号记录 {ident} 缺少已保存的统计或评估")
            metadata = pick(dict(account), ("label", "platform", "account_type", "currency"))
            metadata["id"] = f"public-{ident}"
            result.append(public_entry(metadata, stored, clean_assessment(dict(review), logins),
                                       strategy=ident in strategy_ids))
    return result


@lru_cache(maxsize=2)
def read_catalog(path, _modified, _size):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def public_catalog(path):
    if not path:
        return []
    path = Path(path)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return []
    return read_catalog(path, stat.st_mtime_ns, stat.st_size)


def main():
    parser = argparse.ArgumentParser(description="导出指定的已评估观摩账号公开数据")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--accounts", type=int, nargs="+", required=True)
    parser.add_argument("--strategies", type=int, nargs="+", default=[])
    args = parser.parse_args()
    catalog = make_catalog(args.database, args.accounts, args.strategies)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as file:
            path = Path(file.name)
            json.dump(catalog, file, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        os.replace(path, args.output)
    finally:
        if path:
            path.unlink(missing_ok=True)
    print(f"已导出 {len(catalog)} 个公开分析")


if __name__ == "__main__":
    main()
