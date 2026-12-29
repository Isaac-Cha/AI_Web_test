"""Queue report calculation independently of the HTTP request and publish saved JSON."""

import json
import logging
import sqlite3
from collections import Counter
from datetime import date
from contextlib import closing
from time import monotonic, time

from collectors.align_reference_clocks import prepare_shared_references
from profit_curve import profit_curve_thumbnail
from reports import BalanceLedger, report
from risk import QUOTE_COVERAGE_NOTES
from storage import account_data, connect, manual_funding_rows


PERIODS = ("day", "week", "month", "quarter", "year")
ACTIVE = ("queued", "running")
STATISTICS_VERSION = 8
LOG = logging.getLogger(__name__)


class ReplacedJob(Exception):
    pass


def report_job(db, account):
    row = db.execute("SELECT * FROM report_jobs WHERE account=?", (account,)).fetchone()
    return dict(row) if row else None


def enqueue_report(db, account, *, candidates=None, seconds=None, recalculate=True, replace=False):
    """Call within the same write transaction as changes to the input data."""
    current = report_job(db, account)
    if current and current["state"] in ACTIVE and not replace and (not recalculate or current["recalculate"]):
        return current
    generation = current["generation"] + 1 if current else 1
    candidates = candidates if candidates is not None else current["candidates"] if current else 5
    seconds = seconds if seconds is not None else current["seconds"] if current else 3
    recalculate = recalculate or bool(current and current["state"] in ACTIVE and current["recalculate"])
    stamp = time()
    db.execute("""INSERT INTO report_jobs (account,generation,state,candidates,seconds,recalculate,queued_at,updated_at,phase)
                  VALUES (?,?,'queued',?,?,?,?,?,'queued')
                  ON CONFLICT(account) DO UPDATE SET generation=excluded.generation,state=excluded.state,
                  candidates=excluded.candidates,seconds=excluded.seconds,recalculate=excluded.recalculate,
                  queued_at=excluded.queued_at,updated_at=excluded.updated_at,phase=excluded.phase,
                  done=0,total=0,priced=0,pending=0,error=NULL""",
               (account, generation, candidates, seconds, int(recalculate), stamp, stamp))
    return report_job(db, account)


def refresh_statistics(db, account):
    return enqueue_report(db, account, recalculate=False, replace=True)


def needs_statistics(db, account):
    return db.execute("""SELECT
        NOT EXISTS (SELECT 1 FROM report_jobs WHERE account=a.id AND state IN ('queued','running','failed'))
        AND NOT EXISTS (SELECT 1 FROM report_cache WHERE account=a.id AND period='day'
                        AND json_extract(body,'$.statistics_version')=?)
        AND (EXISTS (SELECT 1 FROM trades WHERE account=a.id)
             OR EXISTS (SELECT 1 FROM snapshots WHERE account=a.id)
             OR EXISTS (SELECT 1 FROM cash WHERE account=a.id)
             OR EXISTS (SELECT 1 FROM manual_funding WHERE account=a.id))
        FROM accounts a WHERE a.id=?""", (STATISTICS_VERSION, account)).fetchone()


def prepare_statistics(db, account):
    needed = needs_statistics(db, account)
    if needed and needed[0]:
        with db:
            db.execute("BEGIN IMMEDIATE")
            needed = needs_statistics(db, account)
            if needed and needed[0]:
                refresh_statistics(db, account)


def claim(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM report_jobs WHERE state='queued' ORDER BY queued_at LIMIT 1").fetchone()
        if not row:
            return None
        db.execute("""UPDATE report_jobs SET state='running',phase='prepare',updated_at=?
                      WHERE account=? AND generation=?""", (time(), row["account"], row["generation"]))
    return dict(row)


def progress(db, job, phase, done=0, total=0):
    with db:
        changed = db.execute("""UPDATE report_jobs SET phase=?,done=?,total=?,updated_at=?
                              WHERE account=? AND generation=? AND state='running'""",
                             (phase, done, total, time(), job["account"], job["generation"]))
        if not changed.rowcount:
            raise ReplacedJob


def position_profile(trades):
    events = []
    durations = []
    for trade in trades:
        opened, closed = trade["opened"], trade["closed"]
        if closed is not None:
            durations.append(closed - opened)
        if closed is not None and closed <= opened:
            continue
        event = trade["symbol"], trade["side"]
        events.append((opened, 1, *event))
        if closed is not None:
            events.append((closed, -1, *event))
    active = Counter()
    same_side = opposite_side = opened_count = 0
    for _, change, symbol, side in sorted(events):
        if change > 0:
            opened_count += 1
            same_side += active[symbol, side] > 0
            opposite_side += active[symbol, "sell" if side == "buy" else "buy"] > 0
        active[symbol, side] += change
    return dict(opening_events=opened_count, same_side_overlap=same_side, opposite_side_overlap=opposite_side,
                timed_exits=len(durations), under_3_seconds=sum(0 <= elapsed < 3000 for elapsed in durations),
                under_10_seconds=sum(0 <= elapsed < 10000 for elapsed in durations))


def weekday_risk_counts(days):
    weekdays = [d for d in days if date.fromisoformat(d["date"]).weekday() < 5]
    return (sum(bool(d.get("batch")) for d in weekdays),
            sum(any(item["reason"] not in QUOTE_COVERAGE_NOTES for item in d.get("pending", ()))
                for d in weekdays))


def calculate(job, writer, open_db, *, on_saved=None, changed_days=None):
    account = job["account"]
    candidates, seconds = job["candidates"], job["seconds"]
    report_args = dict(candidate_count=candidates, seconds=seconds)
    last_update = 0
    calibration_warning = None
    if job["recalculate"]:
        progress(writer, job, "references")
        try:
            prepare_shared_references(writer, account, job["generation"])
        except (sqlite3.Error, OSError, ValueError):
            LOG.warning("Account %s reference calibration unavailable", account, exc_info=True)
            calibration_warning = "部分参考报价暂未完成时间核对，已继续计算可用报价。"

    def risk_progress(index, total, day):
        nonlocal last_update
        stamp = monotonic()
        if index == 1 or stamp - last_update >= 2:
            progress(writer, job, "risk", index - 1, total)
            last_update = stamp

    with closing(open_db()) as db:
        db.execute("BEGIN")
        revision = db.execute("SELECT revision FROM data_revisions WHERE account=?", (account,)).fetchone()
        inputs = account_data(db, account)
        manual_initial = next((entry for entry in manual_funding_rows(db, account) if entry["kind"] == "initial"), None)
        ledger = BalanceLedger(*inputs, manual_initial=manual_initial)
        if job["recalculate"]:
            first = report(db, account, PERIODS[0], manual_scan=True, progress=risk_progress, changed_days=changed_days,
                           inputs=inputs, ledger=ledger, **report_args)
        else:
            saved = db.execute("SELECT body FROM saved_risks WHERE account=?", (account,)).fetchone()
            first = report(db, account, PERIODS[0], risk_snapshot=json.loads(saved[0]) if saved else None,
                           inputs=inputs, ledger=ledger, **report_args)
        if summary := first.get("summary"):
            drawdown = summary["equity_dd"]
            first["list_statistics"] = dict(
                balance=summary["balance"], balance_time=summary["balance_time"], balance_source=summary["balance_source"],
                net_profit=summary["profit"], trade_days=summary["trade_days"],
                initial=summary["initial"], initial_source=summary["initial_source"],
                max_drawdown=drawdown["percent"] if drawdown else None,
                drawdown_source=drawdown["source"] if drawdown else None,
                sample_loss=summary["sample_loss"],
                **{key: summary[key] for key in ("total_return", "day_return", "week_return", "month_return", "annual_return")})
        risk = first.get("risk")
        first["profit_curve_thumbnail"] = profit_curve_thumbnail(ledger.profit_curve)
        first["position_profile"] = position_profile(inputs[1])
        first["statistics_version"] = STATISTICS_VERSION
        bodies = {PERIODS[0]: json.dumps(first, ensure_ascii=False, allow_nan=False, separators=(",", ":"))}
        for index, period in enumerate(PERIODS[1:], 1):
            progress(writer, job, "statistics", index, len(PERIODS))
            value = report(db, account, period, risk_snapshot=risk, inputs=inputs, ledger=ledger, **report_args)
            value["statistics_version"] = STATISTICS_VERSION
            bodies[period] = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    days = risk["days"] if risk else []
    priced, pending = weekday_risk_counts(days)
    warning = "部分参考报价暂时无法读取，已保存可计算的结果。" if risk and risk.get("retryable") else calibration_warning
    with writer:
        writer.execute("BEGIN IMMEDIATE")
        current = report_job(writer, account)
        if not current or current["generation"] != job["generation"] or current["state"] != "running":
            raise ReplacedJob
        if job["recalculate"] and risk and days and revision:
            writer.execute("""INSERT INTO saved_risks VALUES (?,?,?,?,?,?,1)
                              ON CONFLICT(account) DO UPDATE SET revision=excluded.revision,
                              candidates=excluded.candidates,seconds=excluded.seconds,source=excluded.source,
                              body=excluded.body,track_live_revision=1""",
                           (account, revision[0], candidates, seconds, risk.get("source") or "账号报价",
                            json.dumps(risk, ensure_ascii=False, allow_nan=False, separators=(",", ":"))))
            if not warning:
                writer.execute("DELETE FROM risk_dirty_days WHERE account=? AND revision<=?", (account, revision[0]))
        writer.executemany("""INSERT INTO report_cache VALUES (?,?,?,?)
                              ON CONFLICT(account,period) DO UPDATE SET signature=excluded.signature,body=excluded.body""",
                           ((account, period, f"job:{job['generation']}", body) for period, body in bodies.items()))
        if on_saved:
            on_saved(writer, job, bodies)
        writer.execute("""UPDATE report_jobs SET state='done',phase='done',done=total,updated_at=?,priced=?,pending=?,error=?
                          WHERE account=? AND generation=?""",
                       (time(), priced, pending, warning, account, job["generation"]))


def run_report_jobs(stop, open_db=connect):
    with closing(open_db()) as db, db:
        db.execute("""UPDATE report_jobs SET state='queued',phase='queued',done=0,total=0,updated_at=?
                      WHERE state='running'""", (time(),))
    with closing(open_db()) as db:
        for account, in db.execute("SELECT id FROM accounts ORDER BY id").fetchall():
            prepare_statistics(db, account)
    while not stop.is_set():
        try:
            with closing(open_db()) as db:
                job = claim(db)
                if not job:
                    stop.wait(1)
                    continue
                try:
                    calculate(job, db, open_db)
                except ReplacedJob:
                    continue
                except Exception as error:
                    LOG.exception("Account %s statistics job failed", job["account"])
                    with db:
                        db.execute("""UPDATE report_jobs SET state='failed',phase='failed',error=?,updated_at=?
                                      WHERE account=? AND generation=? AND state='running'""",
                                   (str(error)[:400], time(), job["account"], job["generation"]))
        except sqlite3.Error:
            LOG.exception("Report job queue temporarily unavailable")
            stop.wait(2)
