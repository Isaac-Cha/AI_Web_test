import csv
import hashlib
import io
import math
from contextlib import closing
from datetime import date, time
from pathlib import Path

from storage import DAY, EPOCH, as_time, changed, connect, day_number, mark_risk_days, time_key, upsert_account


class FixedLengthBody(io.RawIOBase):
    def __init__(self, stream, length):
        self.stream = stream
        self.remaining = length

    def readable(self):
        return True

    def readinto(self, buffer):
        if not self.remaining:
            return 0
        size = self.stream.readinto(memoryview(buffer)[:self.remaining])
        if not size:
            raise ValueError("上传中断，原有报价已保留")
        self.remaining -= size
        return size


def read_ticks(source, stats):
    if not hasattr(source, "peek"):
        source = io.BufferedReader(source)
    prefix = source.peek(3)
    encoding = "utf-16" if prefix.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    with io.TextIOWrapper(source, encoding=encoding, newline="") as text:
        def lines():
            while line := text.readline(32769):
                if len(line) > 32768:
                    raise ValueError("MT5 报价文件包含超长行，请检查文件格式")
                yield line

        remaining = lines()
        header = next(remaining, "")
        delimiter = max(("\t", ";", ","), key=header.count)
        names = [field.strip().upper() for field in next(csv.reader([header], delimiter=delimiter))]
        required = ("<DATE>", "<TIME>", "<BID>", "<ASK>")
        if len(names) != len(set(names)) or any(name not in names for name in required):
            raise ValueError("请选择包含 DATE、TIME、BID 和 ASK 的 MT5 原始 Tick 文件")
        columns = tuple(names.index(name) for name in required)
        reader = csv.reader(remaining, delimiter=delimiter, strict=True)
        day_text = None
        previous = None
        bid = ask = None
        try:
            for row in reader:
                if not row or not any(row):
                    continue
                if len(row) != len(names):
                    raise ValueError("列数与表头不符")
                day, hour, raw_bid, raw_ask = (row[index] for index in columns)
                if day != day_text:
                    day_start = (date.fromisoformat(day.replace(".", "-")) - EPOCH.date()).days * DAY
                    day_text = day
                    bid = ask = None
                clock = time.fromisoformat(hour)
                if clock.tzinfo:
                    raise ValueError("请使用 MT5 导出的服务器时间")
                stamp = day_start + ((clock.hour * 60 + clock.minute) * 60 + clock.second) * 1000 + clock.microsecond // 1000
                if previous is not None and stamp < previous:
                    raise ValueError("报价时间逆序，请按时间升序导出")
                previous = stamp
                if raw_bid:
                    bid = float(raw_bid)
                if raw_ask:
                    ask = float(raw_ask)
                if not (raw_bid or raw_ask) or bid is None or ask is None or not (math.isfinite(ask) and math.isfinite(bid) and ask >= bid > 0):
                    stats["skipped"] += 1
                    continue
                yield stamp, bid, ask
        except (ValueError, csv.Error) as exc:
            raise ValueError(f"MT5 报价文件第 {reader.line_num + 1} 行：{exc}") from exc


def import_ticks(db, account, symbol, source):
    stats = dict(read=0, inserted=0, skipped=0)
    first = latest = None
    batch = []
    sql = "INSERT OR IGNORE INTO quotes VALUES (?,?,?,?,?)"
    with db:
        db.execute("BEGIN IMMEDIATE")
        before = db.total_changes
        for stamp, bid, ask in read_ticks(source, stats):
            if first is None:
                first = stamp
            latest = stamp
            batch.append((account, symbol, stamp, bid, ask))
            stats["read"] += 1
            if len(batch) >= 50000:
                db.executemany(sql, batch)
                batch.clear()
        if batch:
            db.executemany(sql, batch)
        if first is None:
            raise ValueError("文件没有可用的双边报价，请在 MT5 导出 Bid／Ask Tick")
        stats["inserted"] = db.total_changes - before
        if stats["inserted"]:
            changed(db, account)
    return dict(stats, first=as_time(first), last=as_time(latest))


def link_reference(db, account, symbol, dataset, quote_account, quote_symbol, offset, label):
    primary = db.execute("SELECT dataset,quote_account,quote_symbol FROM risk_quote_links WHERE account=? AND symbol=?",
                         (account, symbol)).fetchone()
    values = (account, symbol, dataset, quote_account, quote_symbol, offset, label)
    if primary and tuple(primary) != (dataset, quote_account, quote_symbol):
        db.execute("""INSERT INTO risk_quote_alternates VALUES (?,?,?,?,?,?,?)
                      ON CONFLICT(account,symbol,dataset,quote_account,quote_symbol) DO UPDATE SET
                      offset_ms=excluded.offset_ms,source=excluded.source""", values)
    else:
        db.execute("""INSERT INTO risk_quote_links VALUES (?,?,?,?,?,?,?)
                      ON CONFLICT(account,symbol) DO UPDATE SET offset_ms=excluded.offset_ms,source=excluded.source""", values)


def import_reference(db, account, symbol, quote_symbol, label, offset, source):
    target = db.execute("SELECT platform,server,login,currency FROM accounts WHERE id=?", (account,)).fetchone()
    if target is None:
        raise ValueError("请选择存在的观摩账号")
    if not all((symbol, quote_symbol, label)) or len(symbol) > 40 or len(quote_symbol) > 40 or len(label) > 120:
        raise ValueError("请填写订单品种、报价品种及报价来源")
    if abs(offset) > 1440:
        raise ValueError("时间偏移请使用正负 1440 分钟以内的整数")
    key = hashlib.sha256(repr((account, tuple(target), symbol, quote_symbol, label)).encode()).hexdigest()[:24]
    dataset = f"mt5-ticks-{key}.sqlite3"
    path = Path(db.execute("PRAGMA database_list").fetchone()[2]).with_name(dataset)
    with closing(connect(path)) as ref:
        ref_id = upsert_account(ref, dict(platform="MT5", server="MT5 CSV", login="1", currency=target["currency"], label=label))
        result = import_ticks(ref, ref_id, quote_symbol, source)
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT platform,server,login,currency FROM accounts WHERE id=?", (account,)).fetchone()
        if current != target:
            raise ValueError("导入期间账号已更改，报价尚未关联")
        link_reference(db, account, symbol, dataset, ref_id, quote_symbol, offset * 60000, label + " · MT5 参考 Tick")
        if result["inserted"]:
            first = day_number(time_key(result["first"]) - offset * 60000)
            last = day_number(time_key(result["last"]) - offset * 60000)
            changed(db, account)
            mark_risk_days(db, account, range(first, last + 1))
    return result
