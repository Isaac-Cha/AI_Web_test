from bisect import bisect_left, bisect_right
from collections import OrderedDict, defaultdict
from contextlib import ExitStack, closing
from dataclasses import dataclass
from heapq import merge
from itertools import groupby
from math import fsum, isfinite
import logging
from pathlib import Path
import re
import sqlite3
from statistics import median
from threading import Lock
try:
    import numpy as np
except ImportError:
    np = None

from quote_partitions import QuotePartitions, reference_path
from storage import DAY, as_date, as_time, day_number, market_key, rows, time_key

RISK_VERSION = 11
MINUTE = 60_000
MAX_TICK_GAP = 30_000
QUOTE_COVERAGE_NOTES = frozenset(("持仓区间报价不完整", "部分持仓片段无逐笔报价"))
LOG = logging.getLogger(__name__)
HISTDATA_FOREX = {f"histdata-{symbol}-library.sqlite3" for symbol in ("audusd", "eurusd", "gbpusd", "usdjpy")}
HISTDATA_UTC = HISTDATA_FOREX | {"histdata-xauusd-library.sqlite3"}


@dataclass
class Batch:
    key: str
    symbol: str
    side: str
    trades: list

    def segments(self, start, stop):
        events = defaultdict(list)
        for trade in self.trades:
            first = max(start, trade["opened"])
            last = min(stop, trade["closed"] if trade["closed"] is not None else stop)
            if first >= last:
                continue
            lots = trade["lots"]
            scale = trade["contract"] * trade["conversion"] if trade["contract"] and trade["conversion"] else None
            events[first].append((1, lots, trade["entry"], scale))
            events[last].append((-1, lots, trade["entry"], scale))
        lots = weighted = sized = 0.0
        missing = 0
        points = sorted(events)
        for first, last in zip(points, points[1:]):
            lots = fsum([lots] + [direction * size for direction, size, _, _ in events[first]])
            weighted = fsum([weighted] + [direction * size * price * scale
                                          for direction, size, price, scale in events[first] if scale is not None])
            sized = fsum([sized] + [direction * size * scale
                                    for direction, size, _, scale in events[first] if scale is not None])
            missing += sum(direction for direction, _, _, scale in events[first] if scale is None)
            if lots > 1e-9:
                yield first, last, lots, None if missing else weighted, None if missing else sized


def make_batches(trades, window_seconds):
    def family(trade):
        return trade["symbol"], trade["side"], trade["magic"] or ""

    answer = []
    for (symbol, side, magic), matching in groupby(sorted(trades, key=family), key=family):
        members = list(matching)
        closed = sorted((t for t in members if t["closed"] is not None), key=lambda t: (t["closed"], t["ticket"]))
        current = []
        for trade in closed:
            if current and (trade["closed"] - current[-1]["closed"] > window_seconds * 1000
                            or trade["opened"] >= current[0]["closed"]):
                answer.append(Batch(current[0]["ticket"], symbol, side, current))
                current = []
            current.append(trade)
        if current:
            answer.append(Batch(current[0]["ticket"], symbol, side, current))
        active = [t for t in members if t["closed"] is None]
        for _, group in groupby(sorted(active, key=lambda t: magic or t["position"]), key=lambda t: magic or t["position"]):
            current = list(group)
            answer.append(Batch(current[0]["ticket"], symbol, side, current))
    return answer


def use_single_orders(batches, trades):
    # Small overlaps are common in nominally one-order strategies. Dense positions
    # and systematic batch exits still use the position-batch method.
    settled = [trade for trade in trades if trade["closed"] is not None and trade["symbol"] != "Archived"]
    single = sum(len(batch.trades) == 1 and batch.trades[0]["closed"] is not None
                 and batch.symbol != "Archived" for batch in batches)
    if not settled or single < len(settled) * .9:
        return False
    events = [(trade["opened"], 1) for trade in trades if trade["closed"] != trade["opened"]]
    events.extend((trade["closed"], -1) for trade in settled if trade["closed"] > trade["opened"])
    opened = 0
    for _, change in sorted(events):
        opened += change
        if opened > 4:
            return False
    return True


def fixed_manual_lots(trades, description):
    sizes = {}
    manual = False
    for trade in trades:
        if trade["symbol"] == "Archived":
            continue
        if trade["origin"] == "expert":
            return False
        manual |= trade["origin"] == "manual"
        symbol = market_key(trade["symbol"])
        size = trade["lots"]
        if abs(sizes.setdefault(symbol, size) - size) > 1e-8:
            return False
    return bool(sizes and (manual or re.search(r"手工|手动|纯人工|人工做|人工操盘", description)))


class QuoteReader:
    def __init__(self, db, account, references=None):
        self.db = db
        self.account = account
        self.references = references or {}
        self.quote_symbols = defaultdict(list)
        for row in db.execute("SELECT DISTINCT symbol FROM quotes WHERE account=?", (account,)):
            self.quote_symbols[market_key(row[0])].append(row[0])
        self.minute_symbols = defaultdict(list)
        for row in db.execute("SELECT DISTINCT symbol FROM quote_minutes WHERE account=?", (account,)):
            self.minute_symbols[market_key(row[0])].append(row[0])
        self.minutes = {}
        self.reference_symbols = defaultdict(list)
        for name in self.references:
            self.reference_symbols[market_key(name)].append(name)
        self.sources = {}
        self.cache = OrderedDict()
        self.gaps = {}
        self.ranges = {}
        self.errors = set()
        self.logged_errors = set()
        self.read_days = 0

    @staticmethod
    def clock_offset(link, day):
        offsets = link.get("clock_days")
        if offsets is None:
            return link["offset_ms"], False
        if day in offsets:
            return offsets[day], False
        nearby = [offset for known_day, offset in offsets.items() if abs(known_day - day) <= 7]
        if nearby and len(set(nearby)) == 1:
            return nearby[0], True
        return None, False

    def minute_available(self, symbol):
        family = market_key(symbol)
        return bool(self.minute_symbols.get(family) or any(
            link.get("has_minutes") for name in self.reference_symbols[family] for link, _ in self.references[name]))

    def bounds(self, symbol, day):
        key = symbol, day
        if key not in self.ranges:
            row = self.db.execute("SELECT bid_low,ask_high,verified FROM quote_days WHERE account=? AND symbol=? AND day=?",
                                  (self.account, symbol, day)).fetchone()
            self.ranges[key] = tuple(row) if row else (None, None, 0)
        return self.ranges[key]

    def tape(self, symbol, day, windows=None):
        key = symbol, day
        if key not in self.cache:
            time, bid, ask = [], [], []
            query = """SELECT time,bid,ask FROM quotes
                       WHERE account=? AND symbol=? AND time>=? AND time<? ORDER BY time,bid,ask"""
            if windows is None:
                windows = [(day * DAY, (day + 1) * DAY)]
            def read(connection, quote_account, quote_symbol, offset, params, partitions=None):
                result = ([], [], [])
                for first, last in params:
                    begin, end = first + offset, last + offset
                    quotes = partitions.quotes(connection, quote_account, quote_symbol, begin, end) if partitions else connection.execute(
                        query, (quote_account, quote_symbol, begin, end))
                    for stamp, b, a in quotes:
                        result[0].append(stamp - offset)
                        result[1].append(b)
                        result[2].append(a)
                return result
            def points_in(tape, window):
                first, last = map(lambda stamp: bisect_left(tape[0], stamp), window)
                return tuple(series[first:last] for series in tape)

            own = read(self.db, self.account, symbol, 0, windows)
            sections = [(window, points_in(own, window), "账号报价") for window in windows]
            family = market_key(symbol)
            ref_names = [symbol] + [name for name in self.reference_symbols[family] if name != symbol]
            sources = [(link, source_db) for name in ref_names for link, source_db in self.references.get(name, ())]
            aliases = [(dict(quote_account=self.account, quote_symbol=name, offset_ms=0,
                             source=f"账号报价（品种 {name}）"), self.db)
                       for name in self.quote_symbols[family] if name != symbol]
            for link, source_db in aliases + sources:
                incomplete = [i for i, (window, tape, _) in enumerate(sections) if not self._continuous(tape[0], [window])]
                if not incomplete:
                    break
                offset, inferred_offset = self.clock_offset(link, day)
                if offset is None:
                    continue
                source = link["source"] + (" · 邻近日期时差一致" if inferred_offset else "")
                try:
                    fallback = read(source_db, link["quote_account"], link["quote_symbol"], offset,
                                    [sections[i][0] for i in incomplete], link.get("partitions"))
                except (sqlite3.Error, OSError, ValueError, ImportError) as error:
                    self.errors.add(key)
                    issue = (link["source"], type(error), str(error))
                    if issue not in self.logged_errors:
                        LOG.warning("Account %s quote source %s (%s): %s", self.account, link["source"],
                                    as_date(day), error)
                        self.logged_errors.add(issue)
                    continue
                for i in incomplete:
                    window, tape, _ = sections[i]
                    candidate = points_in(fallback, window)
                    if not candidate[0]:
                        continue
                    base_score = self._coverage_score(tape[0], [window])
                    candidate_score = self._coverage_score(candidate[0], [window])
                    if tape[0] and not candidate_score[0]:
                        edges = [window[0], *tape[0], window[1]]
                        extra = [points_in(candidate, (left + int(left >= tape[0][0]), right)) for left, right in zip(edges, edges[1:])
                                 if right - left > MAX_TICK_GAP]
                        additions = sum(len(block[0]) for block in extra)
                        if additions:
                            merged = list(merge(zip(*tape), *(zip(*part) for part in extra), key=lambda row: row[0]))
                            supplemented = tuple(list(column) for column in zip(*merged))
                            score = self._coverage_score(supplemented[0], [window])
                            if score > base_score and score >= candidate_score:
                                combined_source = "、".join(dict.fromkeys((sections[i][2], source)))
                                sections[i] = (window, supplemented, combined_source)
                                continue
                    if candidate_score > base_score:
                        sections[i] = (window, candidate, source)
            self.sources[key] = "、".join(dict.fromkeys(source for _, tape, source in sections if tape[0])) or None
            time, bid, ask = ([value for _, tape, _ in sections for value in tape[i]] for i in range(3))
            self.gaps[key] = [right for left, right in zip(time, time[1:]) if right - left > MAX_TICK_GAP]
            self.cache[key] = (time, np.asarray(bid), np.asarray(ask)) if np is not None else (time, bid, ask)
            self.read_days += 1
            if len(self.cache) > 4:
                discarded, _ = self.cache.popitem(last=False)
                self.gaps.pop(discarded, None)
                self.sources.pop(discarded, None)
                self.errors.discard(discarded)
        self.cache.move_to_end(key)
        return self.cache[key]

    def source(self, symbol, day):
        return self.sources.get((symbol, day))

    def minute_extreme(self, symbol, day, side, first, last, gaps):
        if not gaps or not self.minute_available(symbol):
            return None, []
        family = market_key(symbol)
        key = symbol, day
        if key not in self.minutes:
            self.minutes = {entry: data for entry, data in self.minutes.items() if entry[1] == day}
            bars = {}
            def read(db, account, name, offset):
                for stamp, low, high in db.execute(
                    """SELECT time,bid_low,ask_high FROM quote_minutes WHERE account=? AND symbol=?
                        AND time>=? AND time<? ORDER BY time""", (account, name, day * DAY + offset, (day + 1) * DAY + offset)
                ):
                    if (stamp - offset) % MINUTE == 0:
                        bars.setdefault(stamp - offset, (low, high))
            for name in sorted(self.minute_symbols[family], key=lambda name: name != symbol):
                read(self.db, self.account, name, 0)
            for name in sorted(self.reference_symbols[family], key=lambda name: name != symbol):
                for link, db in self.references[name]:
                    offset, _ = self.clock_offset(link, day)
                    if link.get("has_minutes") and offset is not None:
                        read(db, link["quote_account"], link["quote_symbol"], offset)
            self.minutes[key] = bars
        bars = self.minutes[key]
        minutes = sorted({stamp for lo, hi in gaps
                          for stamp in range(max((first + MINUTE - 1) // MINUTE, lo // MINUTE) * MINUTE,
                                             min(last // MINUTE * MINUTE, hi), MINUTE) if stamp in bars})
        if not minutes:
            return None, []
        index = 0 if side == "buy" else 1
        extreme = (min if side == "buy" else max)(minutes, key=lambda stamp: bars[stamp][index])
        return (extreme, bars[extreme][index]), minutes

    def uncovered(self, symbol, day, first, last):
        times, _, _ = self.tape(symbol, day)
        gaps = self.gaps[symbol, day]
        lo = bisect_left(times, first)
        hi = bisect_left(times, last, lo)
        if lo == hi:
            return [(first, last)]
        missing = []
        if times[lo] - first > MAX_TICK_GAP:
            missing.append((first, times[lo]))
        gap = bisect_left(gaps, times[lo] + 1)
        while gap < len(gaps) and gaps[gap] <= times[hi - 1]:
            right = gaps[gap]
            missing.append((times[bisect_left(times, right, lo, hi) - 1], right))
            gap += 1
        if last - times[hi - 1] > MAX_TICK_GAP:
            missing.append((times[hi - 1], last))
        return missing

    @staticmethod
    def _continuous(times, windows, maximum_gap=30000):
        for first, last in windows:
            lo = bisect_left(times, first)
            hi = bisect_left(times, last, lo)
            if lo == hi or times[lo] - first > maximum_gap or last - times[hi - 1] > maximum_gap:
                return False
            if any(times[index] - times[index - 1] > maximum_gap for index in range(lo + 1, hi)):
                return False
        return bool(windows)

    @staticmethod
    def _coverage_score(times, windows, maximum_gap=30000):
        covered = 0
        duration = 0
        for first, last in windows:
            lo = bisect_left(times, first)
            hi = bisect_left(times, last, lo)
            if lo == hi:
                continue
            left_gap = times[lo] - first
            right_gap = last - times[hi - 1]
            internal = [times[index] - times[index - 1] for index in range(lo + 1, hi)]
            missing = max(0, left_gap - maximum_gap) + max(0, right_gap - maximum_gap)
            missing += sum(max(0, gap - maximum_gap) for gap in internal)
            duration += last - first - missing
            covered += left_gap <= maximum_gap and right_gap <= maximum_gap and all(gap <= maximum_gap for gap in internal)
        return covered, duration, len(times)

    def extreme(self, symbol, day, side, first, last):
        time, bid, ask = self.tape(symbol, day)
        lo = bisect_left(time, first)
        hi = bisect_left(time, last, lo=lo)
        if lo == hi:
            return None
        values = bid if side == "buy" else ask
        if np is not None:
            index = lo + int(values[lo:hi].argmin() if side == "buy" else values[lo:hi].argmax())
        else:
            pick = min if side == "buy" else max
            index = pick(range(lo, hi), key=values.__getitem__)
        return time[index], float(values[index])

    def usdjpy_loss(self, symbol, day, side, first, last, weighted, sized):
        times, bid, ask = self.tape(symbol, day)
        lo = bisect_left(times, first)
        hi = bisect_left(times, last, lo)
        if lo == hi:
            return None
        if side == "buy":
            index = lo + int(bid[lo:hi].argmin()) if np is not None else min(range(lo, hi), key=bid.__getitem__)
            return times[index], max(0.0, weighted / bid[index] - sized)
        if np is not None:
            values = (sized * ask[lo:hi] - weighted) / bid[lo:hi]
            index = int(values.argmax())
            return times[lo + index], max(0.0, float(values[index]))

        def loss_in_usd(index):
            return (sized * ask[index] - weighted) / bid[index]

        index = max(range(lo, hi), key=loss_in_usd)
        return times[index], max(0.0, loss_in_usd(index))


def loss(side, price, weighted, sized):
    return max(0.0, weighted - sized * price if side == "buy" else sized * price - weighted)


def bound_for(batch, parts, bounds):
    low, high, verified = bounds
    price = low if batch.side == "buy" else high
    if not verified or price is None or any(weighted is None for _, _, _, weighted, _ in parts):
        return None
    return max(loss(batch.side, price, weighted, sized) for _, _, _, weighted, sized in parts)


def without_covered_minutes(gaps, minutes):
    remaining = []
    for first, last in gaps:
        for stamp in minutes:
            if stamp >= last:
                break
            if stamp + MINUTE <= first:
                continue
            if first < stamp:
                remaining.append((first, stamp))
            first = stamp + MINUTE
        if first < last:
            remaining.append((first, last))
    return remaining


def evaluate(reader, batch, parts, day, upper, *, convert_usdjpy=False):
    worst = at = None
    priced = 0
    empty_fragments = []
    used_minutes = set()
    m1_peak = False
    for first, last, _, weighted, sized in parts:
        if weighted is None:
            continue
        if convert_usdjpy:
            mark = reader.usdjpy_loss(batch.symbol, day, batch.side, first, last, weighted, sized)
            if mark is None:
                empty_fragments.append((first, last))
                continue
            time, value = mark
        else:
            extreme = reader.extreme(batch.symbol, day, batch.side, first, last)
            fallback, minutes = reader.minute_extreme(batch.symbol, day, batch.side, first, last,
                                                      reader.uncovered(batch.symbol, day, first, last)
                                                      if reader.minute_available(batch.symbol) else [])
            minute_peak = bool(fallback and (not extreme or
                               loss(batch.side, fallback[1], weighted, sized) > loss(batch.side, extreme[1], weighted, sized)))
            used_minutes.update(minutes)
            mark = fallback if minute_peak else extreme
            if mark is None:
                empty_fragments.append((first, last))
                continue
            time, price = mark
            value = loss(batch.side, price, weighted, sized)
        priced += 1
        if worst is None or value > worst:
            worst, at = value, time
            m1_peak = not convert_usdjpy and minute_peak
    # A source bound can only certify the result if it encloses observed quotes.
    if upper is not None and worst is not None and worst > upper + 1e-7:
        upper = None
    result = dict(batch=batch.key, symbol=batch.symbol, side=batch.side, orders=len(batch.trades),
                lots=max(part[2] for part in parts), cumulative_lots=fsum(trade["lots"] for trade in batch.trades),
                upper=upper, value=worst,
                at=as_time(at) if at is not None else None, priced=priced, segments=len(parts),
                first=as_time(parts[0][0]), last=as_time(parts[-1][1]), used_m1=bool(used_minutes),
                _priced_minutes=sorted(used_minutes),
                precision="m1" if m1_peak else "tick" if worst is not None else None)
    return result, empty_fragments


def portfolio_value(sides, bid, ask, convert):
    _, _, long_size, long_entry, _ = sides.get("buy", (0, 0, 0, 0, 0))
    _, _, short_size, short_entry, _ = sides.get("sell", (0, 0, 0, 0, 0))
    value = (bid * long_size - long_entry) + (short_entry - ask * short_size)
    return value / bid if convert else value


def worst_portfolio_mark(exposure, tapes, dynamic_symbols, first, last):
    # Evaluate on actual Tick timestamps. For other active symbols only use
    # their latest non-future quote, while that quote is still recent.
    slices = []
    for symbol, sides in exposure.items():
        if any(state[4] for state in sides.values()):
            return None
        times, bids, asks = tapes[symbol]
        lo = bisect_left(times, first)
        hi = bisect_left(times, last, lo)
        slices.append((symbol, sides, times, bids, asks, lo, hi))
    if len(slices) == 1:
        symbol, sides, times, bids, asks, lo, hi = slices[0]
        if lo == hi:
            return None
        convert = symbol in dynamic_symbols
        if np is not None:
            values = portfolio_value(sides, bids[lo:hi], asks[lo:hi], convert)
            index = int(values.argmin())
            return times[lo + index], float(values[index])
        index = min(range(lo, hi), key=lambda i: portfolio_value(sides, bids[i], asks[i], convert))
        return times[index], portfolio_value(sides, bids[index], asks[index], convert)

    mark_times = merge(*(times[lo:hi] for _, _, times, _, _, lo, hi in slices))
    best = None
    for stamp, _ in groupby(mark_times):
        values = []
        for symbol, sides, times, bids, asks, _, hi in slices:
            index = bisect_right(times, stamp, 0, hi) - 1
            if index < 0 or stamp - times[index] > MAX_TICK_GAP:
                break
            values.append(portfolio_value(sides, bids[index], asks[index], symbol in dynamic_symbols))
        else:
            floating = fsum(values)
            if best is None or floating < best[1]:
                best = stamp, floating
    return best


def evaluate_portfolio(selected, tapes, sources, dynamic_symbols, reader=None, day=None):
    events = defaultdict(list)
    for batch, parts, _ in selected:
        for first, last, lots, weighted, sized in parts:
            missing = int(weighted is None)
            values = (1, lots, sized or 0.0, weighted or 0.0, missing)
            events[first].append((batch.symbol, batch.side, values))
            events[last].append((batch.symbol, batch.side, tuple(-value for value in values)))
    exposure = {}
    best = None
    processed = priced = 0
    used_m1 = False
    times = sorted(events)
    for first, last in zip(times, times[1:]):
        for symbol, side, change in events[first]:
            sides = exposure.setdefault(symbol, {})
            current = sides.get(side, (0, 0, 0, 0, 0))
            state = tuple(a + b for a, b in zip(current, change))
            if state[0]:
                sides[side] = state
            else:
                sides.pop(side, None)
                if not sides:
                    del exposure[symbol]
        if not exposure:
            continue
        processed += 1
        mark = worst_portfolio_mark(exposure, tapes, dynamic_symbols, first, last)
        minute_peak = False
        if reader and len(exposure) == 1:
            symbol, sides = next(iter(exposure.items()))
            if len(sides) == 1 and symbol not in dynamic_symbols and reader.minute_available(symbol):
                side, (_, _, size, entry, missing) = next(iter(sides.items()))
                if not missing:
                    fallback, minutes = reader.minute_extreme(symbol, day, side, first, last,
                                                              reader.uncovered(symbol, day, first, last))
                    used_m1 = used_m1 or bool(minutes)
                    if fallback:
                        stamp, price = fallback
                        floating = price * size - entry if side == "buy" else entry - price * size
                        if mark is None or floating < mark[1]:
                            mark = stamp, floating
                            minute_peak = True
        if mark is None:
            continue
        priced += 1
        stamp, floating = mark
        if best is None or floating < best["floating"]:
            positions = []
            for batch, _, _ in selected:
                for trade in batch.trades:
                    if trade["opened"] > stamp or (trade["closed"] is not None and stamp >= trade["closed"]):
                        continue
                    times, bids, asks = tapes[trade["symbol"]]
                    quote_index = bisect_right(times, stamp) - 1
                    if quote_index < 0 or stamp - times[quote_index] > MAX_TICK_GAP:
                        continue
                    bid, ask = bids[quote_index], asks[quote_index]
                    price = bid if trade["side"] == "buy" else ask
                    scale = (trade["contract"] or 0) * (trade["conversion"] or 0)
                    pnl = ((price - trade["entry"]) if trade["side"] == "buy"
                           else (trade["entry"] - price)) * trade["lots"] * scale
                    if trade["symbol"] in dynamic_symbols:
                        pnl /= bid
                    positions.append(dict(batch=trade["ticket"], symbol=trade["symbol"], side=trade["side"],
                                          orders=1, lots=trade["lots"], cumulative_lots=trade["lots"],
                                          value=max(0.0, -pnl), floating=pnl, at=as_time(stamp), priced=1,
                                          segments=1, quote_covered=True, quote_source=sources.get(trade["symbol"])))
            positions.sort(key=lambda row: (-row["value"], row["batch"]))
            orders = len(positions)
            lots = fsum(state[1] for sides in exposure.values() for state in sides.values())
            symbols = sorted(exposure)
            best = dict(batch="持仓组合", symbol="、".join(symbols), orders=orders, lots=lots,
                        cumulative_lots=lots, floating=floating, value=max(0.0, -floating), at=as_time(stamp),
                        precision="m1" if minute_peak else "tick",
                        quote_source="、".join(dict.fromkeys(sources[symbol] for symbol in symbols if sources[symbol])),
                        details=positions)
    if best:
        best["used_m1"] = used_m1
    return best, priced, processed


def observed_account(db, account, start, stop):
    records = db.execute(
        """SELECT time,COALESCE(floating,equity-balance-credit) FROM snapshots WHERE account=? AND time>=? AND time<?
        AND (floating IS NOT NULL OR credit IS NOT NULL) ORDER BY time""", (account, start, stop))
    by_day = {}
    for time, floating in records:
        day = day_number(time)
        value = max(0.0, -floating)
        if day not in by_day or value > by_day[day][0]:
            by_day[day] = value, time
    return by_day


def merged_windows(selected):
    windows = sorted((first, last) for _, parts, _ in selected for first, last, *_ in parts)
    merged = []
    for first, last in windows:
        if merged and first <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(last, merged[-1][1])
        else:
            merged.append((first, last))
    return merged


def infer_usd_valuation(trades, currency):
    factors = defaultdict(list)
    # Settled profit is already in deposit units, including US cents. Do not
    # convert it again or assume that a cent account uses standard lots.
    if currency not in ("USD", "USC"):
        return {}
    settlements = defaultdict(list)
    for trade in trades:
        symbol = trade["symbol"]
        base = market_key(symbol)
        if base not in ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "XAUUSD", "BTCUSD", "ETHUSD", "XTIUSD"):
            continue
        if base == "USDJPY" and currency != "USD":
            continue
        if trade["closed"] is None or not trade["exit"] or not trade["profit"]:
            continue
        direction = 1 if trade["side"] == "buy" else -1
        size = (trade["exit"] - trade["entry"]) * direction * trade["lots"]
        if size and base != "USDJPY":
            settlements[symbol].append((size, trade["profit"]))
        min_move = {"XAUUSD": .35, "BTCUSD": .35, "USDJPY": .01}.get(base, .00005)
        min_profit = .01 if base == "BTCUSD" else 2
        if abs(trade["exit"] - trade["entry"]) < min_move or abs(trade["profit"]) < min_profit or trade["profit"] * size <= 0:
            continue
        factor = trade["profit"] * trade["exit"] / size if base == "USDJPY" else trade["profit"] / size
        if isfinite(factor) and factor > 0:
            factors[symbol].append(factor)
    validated = {}
    for symbol, values in factors.items():
        value = round(median(values), 6)
        dynamic = market_key(symbol) == "USDJPY"
        if dynamic and abs(value - 100_000) <= 1_000:
            value = 100_000
        agreed = sum(abs(sample - value) <= value * .01 for sample in values)
        # Confirm the standard one-BTC multiplier against at least two settlements.
        minimum = 2 if symbol.upper().startswith("BTCUSD") and value == 1 else 20
        if value > 0 and agreed >= minimum and agreed >= len(values) * .98:
            validated[symbol] = dict(multiplier=value, samples=agreed)
            if dynamic:
                validated[symbol]["conversion"] = "USDJPY Bid"
    # Small profits are rounded to the smallest account unit. Require a
    # unique scale supported by all settlements, including different moves.
    for symbol, pairs in settlements.items():
        if symbol in validated or len(pairs) < 5 or len({round(abs(size), 9) for size, _ in pairs}) < 3:
            continue
        scales = [10 ** exponent for exponent in range(-2, 9)
                  if all(abs(size * 10 ** exponent - profit) <= .005001 for size, profit in pairs)]
        if len(scales) == 1:
            validated[symbol] = dict(multiplier=scales[0], samples=len(pairs))
    return validated


def pending_inputs(details):
    grouped = defaultdict(list)
    for index, item in enumerate(details):
        span = [(time_key(item["first"]), time_key(item["last"]))]
        reasons = {}
        if not item["segments"]:
            reasons["开平仓时间精度不足"] = span
        else:
            if item["missing_scale"]:
                reasons["缺少品种估值参数"] = span
            if not item["quote_covered"]:
                if item.get("quote_error"):
                    reasons["参考报价源读取失败"] = span
                has_quotes = item["priced"] or item["_coverage_gaps"] != span
                if has_quotes:
                    reason = "持仓区间报价不完整"
                elif item["quote_source"] and span[0][1] - span[0][0] <= MAX_TICK_GAP:
                    reason = "部分持仓片段无逐笔报价"
                else:
                    reason = "缺少持仓区间 Bid / Ask 报价"
                reasons[reason] = item["_coverage_gaps"]
            if item["_empty_fragments"] and item["quote_source"] and (
                item["quote_covered"] or item["priced"]
            ):
                reasons["部分持仓片段无逐笔报价"] = item["_empty_fragments"]
        for reason, windows in reasons.items():
            grouped[item["symbol"], reason].extend((first, last, index) for first, last in windows)
        item.pop("_coverage_gaps", None)
        item.pop("_empty_fragments", None)

    pending = []
    for (symbol, reason), windows in grouped.items():
        merged = []
        for first, last, index in sorted(windows):
            if merged and first <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], last)
                merged[-1][2].add(index)
            else:
                merged.append([first, last, {index}])
        pending.extend(dict(symbol=symbol, reason=reason, first=as_time(first), last=as_time(last), affected=len(affected))
                       for first, last, affected in merged)
    pending.sort(key=lambda entry: (entry["symbol"], entry["first"], entry["reason"]))
    return ([item for item in pending if item["reason"] not in QUOTE_COVERAGE_NOTES],
            [item for item in pending if item["reason"] in QUOTE_COVERAGE_NOTES])


def portfolio_coverage_issues(reader, groups, day):
    pending, notes = [], []
    for symbol, items in groups.items():
        windows = merged_windows(items)
        times, _, _ = reader.tape(symbol, day, windows)
        trades = [trade for batch, _, _ in items for trade in batch.trades]
        for first, last in windows:
            affected = sum(1 for trade in trades if trade["opened"] < last and
                           (trade["closed"] is None or trade["closed"] > first))
            if not affected:
                continue
            lo, hi = bisect_left(times, first), bisect_left(times, last)
            if lo == hi:
                pending.append(dict(symbol=symbol, reason="缺少持仓区间 Bid / Ask 报价",
                                    first=as_time(first), last=as_time(last), affected=affected))
            else:
                for gap_first, gap_last in reader.uncovered(symbol, day, first, last):
                    notes.append(dict(symbol=symbol, reason="持仓区间报价不完整",
                                      first=as_time(gap_first), last=as_time(gap_last), affected=affected))
        for _, parts, _ in items:
            for first, last, _, weighted, _ in parts:
                if weighted is None:
                    affected = sum(1 for trade in trades if trade["opened"] < last and
                                   (trade["closed"] is None or trade["closed"] > first) and
                                   (not trade["contract"] or not trade["conversion"]))
                    pending.append(dict(symbol=symbol, reason="缺少品种换算参数",
                                        first=as_time(first), last=as_time(last), affected=affected or 1))
    def unique(entries):
        result = {}
        for item in entries:
            key = item["symbol"], item["reason"], item["first"], item["last"]
            result[key] = max(result.get(key, {}).get("affected", 0), item.get("affected", 0))
            result[key] = dict(symbol=key[0], reason=key[1], first=key[2], last=key[3], affected=result[key])
        return sorted(result.values(), key=lambda item: (item["symbol"], item["first"], item["reason"]))
    return unique(pending), unique(notes)


def merge_coverage_issues(*groups):
    result = {}
    for entries in groups:
        for item in entries:
            key = item["symbol"], item["reason"], item["first"], item["last"]
            current = result.get(key)
            affected = max((current or {}).get("affected", 0), item.get("affected", 0))
            result[key] = dict(symbol=key[0], reason=key[1], first=key[2], last=key[3], affected=affected)
    return sorted(result.values(), key=lambda item: (item["symbol"], item["first"], item["reason"]))


def complete_risk_day(day):
    return bool(day.get("batch") and (day.get("quote_coverage") is True or day.get("status") == "已由日价上界核实")
                and not day.get("pending") and day.get("precision") != "m1")


def analyze(db, account, trades, first, last, *, count=5, seconds=3, references=None, previous=None, target_days=None,
            progress=None, verify_all_batches=False):
    reader = QuoteReader(db, account, references)
    targets = frozenset(target_days) if target_days is not None else None
    identity = db.execute("""SELECT a.currency,a.label,d.email_text,d.website_text
                             FROM accounts a LEFT JOIN strategy_descriptions d ON d.account=a.id
                             WHERE a.id=?""", (account,)).fetchone()
    currency = identity[0] if identity else ""
    fixed_manual = fixed_manual_lots(trades, " ".join(value for value in identity[1:] if value) if identity else "")
    dynamic_symbols = {trade["symbol"] for trade in trades if currency == "USD" and market_key(trade["symbol"]) == "USDJPY"}
    missing = [trade for trade in trades if not trade["contract"] or (not trade["conversion"] and trade["symbol"] not in dynamic_symbols)]
    missing_symbols = {trade["symbol"] for trade in missing}
    valuation = {symbol: value for symbol, value in infer_usd_valuation(trades, currency).items()
                 if symbol in missing_symbols} if missing else {}
    if valuation or dynamic_symbols:
        trades = [dict(trade, contract=valuation[trade["symbol"]]["multiplier"], conversion=1)
                  if trade["symbol"] in valuation and (not trade["contract"] or not trade["conversion"]) else trade
                  for trade in trades]
        trades = [dict(trade, conversion=1) if trade["symbol"] in dynamic_symbols else trade for trade in trades]
    snapshots = observed_account(db, account, first * DAY, (last + 1) * DAY)
    db_end = db.execute("SELECT MAX(time) FROM snapshots WHERE account=?", (account,)).fetchone()[0]
    batches = make_batches([trade for trade in trades if trade["symbol"] != "Archived"], seconds)
    per_order = fixed_manual or ((count, seconds) == (5, 3) and use_single_orders(batches, trades))
    mode = "portfolio" if fixed_manual else "order" if per_order else "batch"
    complete_days = {}
    reusable = previous if previous and previous.get("version") in (6, 7, 10, RISK_VERSION) and previous.get("mode") == mode else {}
    for row in reusable.get("days", []):
        if complete_risk_day(row):
            day = day_number(time_key(row["date"]))
            if first <= day <= last and (targets is None or day in targets):
                complete_days[day] = row
    by_day = defaultdict(list)
    unresolved = defaultdict(lambda: defaultdict(list))
    if not per_order:
        for trade in trades:
            if trade["symbol"] != "Archived" and trade["opened"] == trade["closed"]:
                day = day_number(trade["opened"])
                if first <= day <= last and (targets is None or day in targets):
                    unresolved[day][trade["symbol"]].append(trade["opened"])
    if per_order:
        batches = [Batch(t["ticket"], t["symbol"], t["side"], [t]) for t in trades if t["symbol"] != "Archived"]
    for batch in batches:
        active_by_day = defaultdict(list)
        for trade in batch.trades:
            end = trade["closed"] if trade["closed"] is not None else db_end
            if end is None or end <= trade["opened"]:
                day = day_number(trade["opened"])
                if per_order and first <= day <= last and day not in complete_days and (targets is None or day in targets):
                    by_day[day].append((batch, []))
                continue
            for day in range(max(first, day_number(trade["opened"])), min(last, day_number(end - 1)) + 1):
                if day not in complete_days and (targets is None or day in targets):
                    active_by_day[day].append(trade)
        for day, active in active_by_day.items():
            stop = (day + 1) * DAY
            if db_end is not None and any(t["closed"] is None for t in active):
                stop = max(db_end + 1, max((t["closed"] or 0 for t in active)))
                stop = min(stop, (day + 1) * DAY)
            daily_batch = Batch(batch.key, batch.symbol, batch.side, active)
            parts = list(daily_batch.segments(day * DAY, stop))
            if parts:
                by_day[day].append((daily_batch, parts))
    daily = []
    days = set(by_day) | set(snapshots) | set(complete_days) | set(unresolved)
    days = sorted(days if targets is None else days & targets)
    for index, day in enumerate(days, 1):
        if progress:
            progress(index, len(days), day)
        if day in complete_days:
            daily.append(complete_days[day])
            continue
        choices = [(batch, parts, bound_for(batch, parts, reader.bounds(batch.symbol, day))
                    if parts and not fixed_manual and batch.symbol not in dynamic_symbols else None)
                   for batch, parts in by_day[day]]
        if not per_order:
            choices.sort(key=lambda item: (-round(fsum(t["lots"] for t in item[0].trades), 8),
                                           -round(max(part[2] for part in item[1]), 8), item[0].key))
        selected, remaining = (choices, []) if per_order or verify_all_batches else (choices[:count], choices[count:])
        groups = defaultdict(list)
        details = []
        for item in choices:
            batch, parts, _ = item
            if parts:
                groups[batch.symbol].append(item)
        for item in selected:
            batch, parts, _ = item
            if not parts:
                stamp = as_time(batch.trades[0]["opened"])
                details.append(dict(batch=batch.key, symbol=batch.symbol, side=batch.side, orders=1,
                                    lots=batch.trades[0]["lots"], cumulative_lots=batch.trades[0]["lots"],
                                    value=None, at=None, priced=0, segments=0, upper=None, quote_source=None,
                                    quote_covered=False, missing_scale=False, status="开平仓时间精度不足",
                                    first=stamp, last=stamp))
        tapes = {}
        tape_sources = {}
        for symbol, items in groups.items():
            windows = merged_windows(items)
            tape = reader.tape(symbol, day, windows)
            source = reader.source(symbol, day)
            tapes[symbol] = tape
            tape_sources[symbol] = source
        for symbol, items in groups.items():
            source = tape_sources[symbol]
            selected_keys = {batch.key for batch, _, _ in selected}
            for batch, parts, upper in items:
                if batch.key not in selected_keys:
                    continue
                item, empty_fragments = evaluate(reader, batch, parts, day, upper if source == "账号报价" else None,
                                                 convert_usdjpy=symbol in dynamic_symbols)
                item["quote_source"] = "、".join(filter(None, (source, "双边 M1" if item["used_m1"] else None))) or None
                item["_empty_fragments"] = empty_fragments
                gaps = [gap for first, last, _, _, _ in parts
                        for gap in reader.uncovered(symbol, day, first, last)]
                item["_coverage_gaps"] = without_covered_minutes(gaps, item.pop("_priced_minutes"))
                item["quote_covered"] = not item["_coverage_gaps"]
                item["quote_error"] = (symbol, day) in reader.errors
                item["missing_scale"] = any(part[3] is None for part in parts)
                if per_order:
                    item["status"] = ("缺少品种换算参数" if item["missing_scale"] else
                                      "缺少持仓时段报价" if item["value"] is None else
                                      "报价覆盖完整" if item["quote_covered"] else "报价覆盖不完整")
                details.append(item)
        total_batches = len(choices)
        remaining_upper = [upper for _, _, upper in remaining if upper is not None]
        unknown = len(remaining) - len(remaining_upper)
        details.sort(key=lambda row: (-round(row["cumulative_lots"], 8), -round(row["lots"], 8), row["batch"]))
        with_value = [row for row in details if row["value"] is not None]
        batch_best = max(with_value, key=lambda row: row["value"], default=None)
        best, priced_intervals, portfolio_intervals = evaluate_portfolio(
            choices, tapes, tape_sources, dynamic_symbols, reader, day)
        portfolio_best = best
        if portfolio_best and portfolio_best.get("used_m1"):
            portfolio_best["quote_source"] = "、".join(filter(None, (portfolio_best.get("quote_source"), "双边 M1")))
        elif portfolio_best is None:
            best = batch_best
        if best is None:
            missing_scale = any(item["missing_scale"] for item in details)
            missing_quotes = any(item["quote_source"] is None for item in details)
            status = ("缺少报价和换算参数" if missing_scale and missing_quotes else
                      "缺少品种换算参数" if missing_scale else "缺少报价" if missing_quotes else "未获取")
            if per_order and details and all(row["segments"] == 0 for row in details):
                status = "开平仓时间精度不足"
            elif portfolio_intervals:
                status = "无可用组合估值"
        elif portfolio_best:
            status = f"同一时点持仓组合 · {best['orders']} 笔"
        elif per_order:
            status = f"逐单浮亏 {len(with_value)}/{len(details)}"
        elif unknown == 0 and all(row["upper"] is not None and row["upper"] <= best["value"] + 1e-7 for row in details) and all(
            amount <= best["value"] + 1e-7 for amount in remaining_upper
        ):
            status = "已由日价上界核实"
        elif verify_all_batches:
            status = "全批次浮亏"
        else:
            status = f"累计手数前 {count} 批次浮亏"
        snapshot = snapshots.get(day)
        pending, coverage_notes = pending_inputs(details)
        portfolio_pending, portfolio_notes = portfolio_coverage_issues(reader, groups, day)
        pending = merge_coverage_issues(pending, portfolio_pending)
        coverage_notes = merge_coverage_issues(coverage_notes, portfolio_notes)
        pending.extend(dict(symbol=symbol, reason="开平仓时间精度不足", first=as_time(min(stamps)),
                            last=as_time(max(stamps)), affected=len(stamps))
                       for symbol, stamps in unresolved.get(day, {}).items())
        retained = details if per_order or not verify_all_batches else details[:count]
        if portfolio_best is None and not fixed_manual and best is not None and best not in retained:
            retained = retained + [best]
        portfolio_coverage = dict(priced=priced_intervals, intervals=portfolio_intervals) if choices else None
        daily.append(dict(date=str(as_date(day)), batch=best, status=status, candidates=total_batches,
                          evaluated=len(details), quote_source=best.get("quote_source") if best else None,
                          precision=("m1" if (best.get("used_m1") if portfolio_best
                                             else any(item.get("used_m1") for item in details))
                                     else "tick") if best else None,
                          quote_coverage=bool(portfolio_best) and portfolio_intervals > 0
                          and priced_intervals == portfolio_intervals and not pending and not coverage_notes,
                          unknown=unknown + sum(row["upper"] is None for row in details),
                          upper=max(remaining_upper + [row["upper"] for row in details if row["upper"] is not None],
                                    default=None) if unknown == 0 and all(row["upper"] is not None for row in details) else None,
                          account_sample=snapshot[0] if snapshot is not None else None,
                          account_at=as_time(snapshot[1]) if snapshot is not None else None,
                          details=retained,
                          portfolio_details=(portfolio_best.get("details", []) if portfolio_best and not portfolio_best.get("used_m1") else []),
                          pending=pending, coverage_notes=coverage_notes, portfolio_coverage=portfolio_coverage))
    sources = sorted({item["quote_source"] for item in daily if item["quote_source"]})
    return dict(days=daily, mode=mode, fixed_manual=fixed_manual, aggregation="account_portfolio",
                quote_days_read=reader.read_days, valuation=valuation,
                all_batches=bool(verify_all_batches and not per_order),
                version=RISK_VERSION,
                retryable=any(item["reason"] == "参考报价源读取失败" for day in daily for item in day.get("pending", [])),
                source="、".join(sources) if sources else None)



# Cache by committed input revision so period switches reuse the same daily results.
_report_cache = OrderedDict()
_cache_lock = Lock()


def linked_sources(db, account, location):
    for link in rows(db, """SELECT *,0 AS priority FROM risk_quote_links WHERE account=?
                            UNION ALL SELECT *,1 AS priority FROM risk_quote_alternates WHERE account=?
                            ORDER BY symbol,priority,dataset""", (account, account)):
        filename = link["dataset"]
        if location and Path(filename).name == filename and filename.endswith(".sqlite3"):
            yield link, reference_path(Path(location).parent, filename)


def account_clock_dataset(dataset, account):
    return f"{dataset}:account:{account}"


def clock_library(db, dataset, account):
    row = db.execute("""SELECT dataset,clock_revision FROM quote_libraries WHERE dataset IN (?,?)
                        ORDER BY dataset=? DESC LIMIT 1""",
                     (dataset, account_clock_dataset(dataset, account), account_clock_dataset(dataset, account))).fetchone()
    return tuple(row) if row else None


def reference_revisions(db, account):
    location = db.execute("PRAGMA database_list").fetchone()[2]
    versions = []
    latest = {}
    for link, source in linked_sources(db, account, location):
        key = source, link["quote_account"]
        if key not in latest:
            latest[key] = None
            if source.is_file():
                try:
                    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True, timeout=2)) as ref:
                        row = ref.execute("SELECT revision FROM data_revisions WHERE account=?", (key[1],)).fetchone()
                        latest[key] = row[0] if row else 0
                except sqlite3.Error:
                    pass
        library = clock_library(db, link["dataset"], account)
        version = [link["symbol"], link["dataset"], latest[key], link["quote_account"], link["quote_symbol"],
                   link["offset_ms"], link["source"], link["priority"]]
        if library:
            version.append(library[1])
            if library[0] != link["dataset"]:
                version.append(library[0])
        versions.append(version)
    return versions


def corroborated_histdata_clocks(db, datasets, server, first, last):
    if not datasets & HISTDATA_FOREX:
        return {}
    estimates = defaultdict(list)
    for dataset, day, offset in db.execute("""SELECT dataset,day,offset_ms FROM quote_library_clock_days
                                              WHERE server=? AND day BETWEEN ? AND ?""", (server, first, last)):
        if dataset in datasets and dataset in HISTDATA_UTC:
            estimates[day].append(offset)
    return {day: offsets[0] for day, offsets in estimates.items() if len(offsets) >= 2 and len(set(offsets)) == 1}


def cached_analysis(db, account, trades, first, last, *, count, seconds, versions=(), previous=None, target_days=None,
                    progress=None, verify_all_batches=False, use_cache=True):
    row = db.execute("SELECT revision FROM data_revisions WHERE account=?", (account,)).fetchone()
    revision = row[0] if row else 0
    location = db.execute("PRAGMA database_list").fetchone()[2]
    scope = frozenset(target_days) if target_days is not None else None
    key = (location, account, revision, first, last, count, seconds, tuple(tuple(version) for version in versions),
           scope, verify_all_batches)
    with _cache_lock:
        if use_cache and key in _report_cache:
            _report_cache.move_to_end(key)
            return _report_cache[key]
    with ExitStack() as stack:
        readers = {}
        quote_partitions = {}
        linked = defaultdict(list)
        server = db.execute("SELECT server FROM accounts WHERE id=?", (account,)).fetchone()
        links = list(linked_sources(db, account, location))
        shared_clocks = corroborated_histdata_clocks(db, {link["dataset"] for link, _ in links}, server[0], first, last) if server else {}
        for link, source in links:
            if not source.is_file():
                continue
            if source not in readers:
                try:
                    connection = stack.enter_context(closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True, timeout=2)))
                    connection.execute("BEGIN")
                    readers[source] = connection
                    partitions = QuotePartitions(connection, source)
                    if partitions.partitions:
                        quote_partitions[source] = partitions
                        stack.callback(partitions.close)
                except sqlite3.Error:
                    readers[source] = None
            if readers[source] is None:
                continue
            if source in quote_partitions:
                link["partitions"] = quote_partitions[source]
            source_db = readers[source]
            link["has_minutes"] = bool(source_db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='quote_minutes'"
            ).fetchone() and source_db.execute(
                "SELECT 1 FROM quote_minutes WHERE account=? AND symbol=? LIMIT 1",
                (link["quote_account"], link["quote_symbol"])
            ).fetchone())
            library = clock_library(db, link["dataset"], account)
            if server and library:
                own_clocks = dict(db.execute("""SELECT day,offset_ms FROM quote_library_clock_days
                                                        WHERE dataset=? AND server=? AND day BETWEEN ? AND ?""",
                                                      (library[0], server[0], first, last)).fetchall())
                link["clock_days"] = shared_clocks | own_clocks if library[0] in HISTDATA_FOREX else own_clocks
            linked[link["symbol"]].append((link, readers[source]))
        result = analyze(db, account, trades, first, last, count=count, seconds=seconds,
                         references=linked, previous=previous, target_days=scope, progress=progress,
                         verify_all_batches=verify_all_batches)
        result["retryable"] = result["retryable"] or any(reader is None for reader in readers.values())
        result["reference_revisions"] = list(versions)
    if result["retryable"]:
        return result
    with _cache_lock:
        _report_cache[key] = result
        if len(_report_cache) > 6:
            _report_cache.popitem(last=False)
    return result
