"""Match reference Tick clocks against an observer account's execution prices."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mt5_tick_import import link_reference
from quote_partitions import QuotePartitions, reference_path
from risk import account_clock_dataset
from storage import DB_PATH, as_date, connect, market_key


HOUR = 3_600_000
MINUTE = 60_000
DAY = 24 * HOUR
SHARED_SOURCES = (
    ("histdata-xauusd-library.sqlite3", "XAUUSD", "XAUUSD", "HistData XAUUSD"),
    ("xauusd-c-reference.sqlite3", "XAUUSD", "XAUUSD.s", "CGTrade-Demo XAUUSD"),
    ("histdata-gbpusd-library.sqlite3", "GBPUSD", "GBPUSD", "HistData GBPUSD"),
    ("histdata-eurusd-library.sqlite3", "EURUSD", "EURUSD", "HistData EURUSD"),
    ("histdata-audusd-library.sqlite3", "AUDUSD", "AUDUSD", "HistData AUDUSD"),
    ("histdata-usdjpy-library.sqlite3", "USDJPY", "USDJPY", "HistData USDJPY"),
)
SOURCES = SHARED_SOURCES + (
    ("histdata-tickmill-reference.sqlite3", "XAUUSD", "XAUUSD", "按 Tickmill 对时的 HistData XAUUSD"),
    ("observer.sqlite3", "XAUUSD", "XAUUSD.s", "CGTrade-Demo 探针 XAUUSD"),
)


def read_only(path):
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)


def collect_fills(workbench, account):
    events = defaultdict(set)
    active_days = defaultdict(set)
    trades = workbench.execute("""SELECT symbol,side,opened,entry,closed,exit FROM trades
                                  WHERE account=? AND symbol<>'Archived'""", (account,))
    last_snapshot = workbench.execute("SELECT MAX(time) FROM snapshots WHERE account=?", (account,)).fetchone()[0]
    for symbol, side, opened, entry, closed, exit_price in trades:
        symbol = market_key(symbol)
        if entry and entry > 0:
            events[symbol, opened // DAY].add((opened, entry, 2 if side == "buy" else 1))
        if closed is not None and exit_price and exit_price > 0:
            events[symbol, closed // DAY].add((closed, exit_price, 1 if side == "buy" else 2))
        end = closed if closed is not None else last_snapshot
        if end is not None and opened < end:
            active_days[symbol].update(range(opened // DAY, (end - 1) // DAY + 1))
    return events, active_days


def independent_samples(events, interval):
    samples = {}
    for stamp, price, axis in sorted(events):
        samples.setdefault(stamp // interval, (stamp, price, axis))
    samples = list(samples.values())
    if len(samples) > 12:
        return [samples[index * (len(samples) - 1) // 11] for index in range(12)]
    return samples


def rank_offsets(db, partitions, symbol, samples, minimum, tolerance):
    results = []
    for shift in range(-13, 14):
        errors = []
        offset = shift * HOUR
        for stamp, price, axis in samples:
            time = stamp + offset
            nearby = partitions.quotes(db, 1, symbol, time - 1500, time + 2501)
            error = min((abs(tick[axis] - price) for tick in nearby), default=None)
            if error is not None:
                errors.append(error)
        if len(errors) >= max(minimum, len(samples) * .65):
            results.append((median(errors), offset, len(errors),
                            sum(error <= tolerance for error in errors) / len(errors)))
    return sorted(results)


def source_span(db, partitions, symbol):
    boundaries = [(p[3], p[4]) for p in partitions.partitions if p[0] == 1 and p[1] == symbol]
    first = db.execute("""SELECT time FROM quotes WHERE account=1 AND symbol=?
                         ORDER BY time LIMIT 1""", (symbol,)).fetchone()
    last = db.execute("""SELECT time FROM quotes WHERE account=1 AND symbol=?
                        ORDER BY time DESC LIMIT 1""", (symbol,)).fetchone()
    if first and last:
        boundaries.append((first[0], last[0]))
    if boundaries:
        return min(pair[0] for pair in boundaries), max(pair[1] for pair in boundaries)
    return None


def estimate(db, partitions, symbol, events, days, prior, peer_offsets=None):
    span = source_span(db, partitions, symbol)
    if span is None:
        return {}
    first, last = span
    # Existing reviewed offsets are kept. New offsets must survive price matching.
    matches = {day: (*values, "既有核验") for day, values in prior.items()}
    rejected = {}
    is_gold = symbol.upper().startswith("XAUUSD")
    pip = .01 if symbol == "USDJPY" else .0001
    price_range, max_error, inlier, margin = (1, .65, 1.25, .25) if is_gold else (3*pip, 3*pip, 5*pip, 2*pip)
    tight_error = .30 if is_gold else 1.5*pip
    for day in sorted(days - matches.keys()):
        if day * DAY > last + 13 * HOUR or (day + 1) * DAY < first - 13 * HOUR:
            continue
        fills = events.get(day, ())
        broad = independent_samples(fills, 5 * MINUTE)
        if len(broad) >= 3 and max(s[1] for s in broad) - min(s[1] for s in broad) >= price_range:
            ranked = rank_offsets(db, partitions, symbol, broad, 3, inlier)
            if len(ranked) >= 2:
                best, second = ranked[:2]
                if best[0] <= max_error and best[3] >= .8 and second[0] - best[0] >= margin:
                    matches[day] = (best[1], best[2], best[0], "当日多时点成交")
                    continue
        minute_samples = independent_samples(fills, MINUTE)
        ranked = rank_offsets(db, partitions, symbol, minute_samples, 1, max_error) if minute_samples else []
        if len(minute_samples) >= 2 and max(s[1] for s in minute_samples) - min(s[1] for s in minute_samples) >= price_range:
            independent = [r for r in ranked if r[2] >= 2]
            if len(independent) >= 2:
                best, second = independent[:2]
                if best[0] <= tight_error and best[3] == 1 and second[0] - best[0] >= margin:
                    matches[day] = (best[1], best[2], best[0], "当日独立成交严核")
                    continue
        peer = (peer_offsets or {}).get(day)
        if ranked and peer is not None:
            best = ranked[0]
            if (best[1] == peer and best[0] <= tight_error and best[3] == 1 and len(ranked) > 1
                    and ranked[1][0] - best[0] >= margin):
                matches[day] = (peer, best[2], best[0], "同服务器时差及本账号成交一致")
                continue
        rejected[day] = (minute_samples, ranked)

    # Sparse days cannot introduce a new offset. Both sides need to corroborate it.
    anchors = sorted(matches)
    for day, (samples, ranked) in rejected.items():
        index = bisect_left(anchors, day)
        if index == 0 or index == len(anchors):
            continue
        before, after = anchors[index - 1:index + 1]
        offset = matches[before][0]
        if offset != matches[after][0]:
            continue
        distance = max(day - before, after - day)
        if samples and distance <= 14:
            supported = next((item for item in ranked if item[1] == offset and item[0] <= max_error and item[3] >= .8), None)
            if supported and all(item[3] < .8 or item[2] < supported[2] or item[0] + margin >= supported[0] for item in ranked):
                matches[day] = (offset, supported[2], supported[0], "当日成交及前后核验日一致")
        elif not samples and distance <= 4:
            matches[day] = (offset, 0, 0.0, "跨日持仓，前后核验日一致")
    return matches


def current_offsets(db, dataset, server):
    return {day: (offset, samples, error) for day, offset, samples, error in db.execute(
        """SELECT day,offset_ms,samples,median_error FROM quote_library_clock_days WHERE dataset=? AND server=?""",
        (dataset, server))}


def revision(db, account):
    return db.execute("SELECT revision FROM data_revisions WHERE account=?", (account,)).fetchone()[0]


def save_offsets(db, account, server, dataset, symbol, quote_symbol, label, clocks):
    scoped = account_clock_dataset(dataset, account)
    prior_days = current_offsets(db, scoped, server).keys()
    if not (clocks or prior_days):
        return
    db.execute("INSERT OR IGNORE INTO quote_libraries VALUES (?,0)", (scoped,))
    before = db.total_changes
    db.executemany("DELETE FROM quote_library_clock_days WHERE dataset=? AND server=? AND day=?",
                   ((scoped, server, day) for day in prior_days - clocks.keys()))
    db.executemany("""INSERT INTO quote_library_clock_days VALUES (?,?,?,?,?,?)
                      ON CONFLICT(dataset,server,day) DO UPDATE SET offset_ms=excluded.offset_ms,
                      samples=excluded.samples,median_error=excluded.median_error
                      WHERE offset_ms!=excluded.offset_ms OR samples!=excluded.samples
                      OR median_error!=excluded.median_error""",
                   ((scoped, server, day, offset, n, error)
                    for day, (offset, n, error, _) in sorted(clocks.items())))
    if db.total_changes != before:
        db.execute("UPDATE quote_libraries SET clock_revision=clock_revision+1 WHERE dataset=?", (scoped,))
    link_reference(db, account, symbol, dataset, 1, quote_symbol, 0, label + " 参考 Tick（按日对时）")


def prepare_shared_references(writer, account, generation=None):
    path = Path(writer.execute("PRAGMA database_list").fetchone()[2])
    sources = [source for source in SHARED_SOURCES if reference_path(path.parent, source[0]).is_file()] if path.is_file() else []
    if not sources:
        return False
    errors = []
    with closing(read_only(path)) as db:
        db.execute("BEGIN")
        server = db.execute("SELECT server FROM accounts WHERE id=?", (account,)).fetchone()[0]
        fills, active_days = collect_fills(db, account)
        pending = []
        for dataset, symbol, quote_symbol, label in sources:
            if not active_days[symbol]:
                continue
            prior = current_offsets(db, dataset, server)
            peer = dict(db.execute("""SELECT day,MIN(offset_ms) FROM quote_library_clock_days
                                      WHERE dataset LIKE ? AND dataset<>? AND server=? AND samples>=3
                                      GROUP BY day HAVING MIN(offset_ms)=MAX(offset_ms)""",
                                   (f"{dataset}:account:%", account_clock_dataset(dataset, account), server)))
            source_path = reference_path(path.parent, dataset)
            try:
                with closing(read_only(source_path)) as quotes, closing(QuotePartitions(quotes, source_path)) as partitions:
                    source_revision = quotes.execute("SELECT revision FROM data_revisions WHERE account=1").fetchone()
                    daily = {day: sorted(fills[symbol, day]) for day in sorted(active_days[symbol]) if (symbol, day) in fills}
                    encoded = json.dumps(("v2", server, source_revision, sorted(prior.items()), sorted(peer.items()),
                                          sorted(active_days[symbol]), daily), separators=(",", ":")).encode()
                    signature = sha256(encoded).hexdigest()
                    saved = db.execute("SELECT signature FROM reference_alignment_state WHERE account=? AND dataset=?",
                                       (account, dataset)).fetchone()
                    if saved and saved[0] == signature:
                        continue
                    clocks = estimate(quotes, partitions, quote_symbol, daily, active_days[symbol], prior, peer)
                    pending.append((dataset, symbol, quote_symbol, label, clocks, signature))
            except (sqlite3.Error, OSError, ValueError) as error:
                errors.append(error)
    if not pending:
        if errors:
            raise errors[0]
        return False
    with writer:
        writer.execute("BEGIN IMMEDIATE")
        if generation is not None and not writer.execute(
            "SELECT 1 FROM report_jobs WHERE account=? AND generation=? AND state='running'", (account, generation)
        ).fetchone():
            return False
        for dataset, symbol, quote_symbol, label, clocks, signature in pending:
            save_offsets(writer, account, server, dataset, symbol, quote_symbol, label, clocks)
            writer.execute("""INSERT INTO reference_alignment_state VALUES (?,?,?)
                              ON CONFLICT(account,dataset) DO UPDATE SET signature=excluded.signature""",
                           (account, dataset, signature))
    if errors:
        raise errors[0]
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("login")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with closing(read_only(DB_PATH)) as db:
        db.execute("BEGIN")
        accounts = db.execute("SELECT id,server FROM accounts WHERE login=?", (args.login,)).fetchall()
        if len(accounts) != 1:
            raise ValueError("账号不存在或账号归属不唯一")
        account, server = accounts[0]
        used_revision = revision(db, account)
        fills, activity = collect_fills(db, account)
        sources = []
        for dataset, symbol, quote_symbol, label in SOURCES:
            path = DB_PATH.with_name(dataset)
            if not path.is_file() or symbol not in activity:
                continue
            daily = {day: fills[symbol, day] for day in activity[symbol] if (symbol, day) in fills}
            with closing(read_only(path)) as quotes, closing(QuotePartitions(quotes, path)) as partitions:
                prior = current_offsets(db, dataset, server)
                clocks = estimate(quotes, partitions, quote_symbol, daily, activity[symbol], prior)
            print(label, len(clocks), "days", dict(Counter(item[3] for item in clocks.values())), flush=True)
            sources.append((dataset, symbol, quote_symbol, label, clocks))
    if args.apply:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if revision(db, account) != used_revision:
                raise ValueError("核对期间历史数据有更新，请重新运行")
            for source in sources:
                save_offsets(db, account, server, *source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("品种", "报价来源", "订单日期", "报价时间减订单时间（小时）", "核对成交样本数", "成交价中位偏差", "依据"))
        for _, symbol, _, label, clocks in sources:
            for day, (offset, count, error, method) in sorted(clocks.items()):
                writer.writerow((symbol, label, as_date(day), offset // HOUR, count,
                                 round(error, 8) if count else "", method))


if __name__ == "__main__":
    main()
