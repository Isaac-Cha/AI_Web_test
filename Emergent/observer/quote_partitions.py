"""Read contiguous quote partitions alongside the indexed SQLite quote table."""

from collections import OrderedDict
from heapq import merge
from pathlib import Path
from zlib import decompress


def reference_path(directory, filename):
    directory = Path(directory)
    released = directory / "quote-library-current" / filename
    return released.resolve() if released.is_file() else directory / filename


class QuotePartitions:
    def __init__(self, db, dataset):
        self.directory = Path(dataset).parent
        self.cache = OrderedDict()
        self.blocks = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quote_partitions'").fetchone():
            self.partitions = db.execute("""SELECT account,symbol,file,first,last,records FROM quote_partitions
                                            ORDER BY first""").fetchall()
        else:
            self.partitions = []
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quote_partition_blocks'").fetchone():
            for file, first, last, offset, length, records in db.execute(
                "SELECT file,first,last,offset,length,records FROM quote_partition_blocks ORDER BY offset"
            ):
                self.blocks.setdefault(file, []).append((first, last, offset, length, records))

    def close(self):
        self.cache.clear()

    def quotes(self, db, account, symbol, first, stop):
        partitions = [row for row in self.partitions if row[0] == account and row[1] == symbol
                      and row[3] < stop and row[4] >= first]
        sqlite_rows = db.execute("""SELECT time,bid,ask FROM quotes
                                   WHERE account=? AND symbol=? AND time>=? AND time<? ORDER BY time,bid,ask""",
                                 (account, symbol, first, stop))
        if not partitions:
            return sqlite_rows
        merged = merge(sqlite_rows, *(self.read_partition(row, first, stop) for row in partitions), key=lambda row: row[0])
        return self.unique_quotes(merged)

    @staticmethod
    def unique_quotes(rows):
        current = None
        prices = set()
        for stamp, bid, ask in rows:
            if stamp != current:
                current = stamp
                prices.clear()
            pair = bid, ask
            if pair not in prices:
                prices.add(pair)
                yield stamp, bid, ask

    def read_partition(self, partition, first, stop):
        import numpy as np

        _, _, name, _, _, size = partition
        if Path(name).name != name:
            raise ValueError("报价分区文件名无效")
        if name in self.blocks:
            return self.read_blocks(name, first, stop)
        if name not in self.cache:
            path = self.directory / name
            dtype = np.dtype([("time", "<i8"), ("bid", "<f8"), ("ask", "<f8")])
            if path.stat().st_size != size * dtype.itemsize:
                raise ValueError("报价分区长度与入库记录不符")
            self.cache[name] = np.memmap(path, mode="r", dtype=dtype, shape=(size,))
            if len(self.cache) > 3:
                self.cache.popitem(last=False)
        self.cache.move_to_end(name)
        ticks = self.cache[name]
        lo, hi = np.searchsorted(ticks["time"], [first, stop])
        selected = ticks[lo:hi]
        return zip(selected["time"].tolist(), selected["bid"].tolist(), selected["ask"].tolist())

    def read_blocks(self, name, first, stop):
        import numpy as np

        dtype = np.dtype([("time", "<i8"), ("bid", "<f8"), ("ask", "<f8")])
        for lower, upper, offset, length, records in self.blocks[name]:
            if lower >= stop or upper < first:
                continue
            key = name, offset
            if key not in self.cache:
                with (self.directory / name).open("rb") as stream:
                    stream.seek(offset)
                    raw = decompress(stream.read(length))
                if len(raw) != records * dtype.itemsize:
                    raise ValueError("压缩报价分区长度与入库记录不符")
                planes = np.frombuffer(raw, dtype=np.uint8).reshape(dtype.itemsize, records)
                self.cache[key] = planes.T.copy().view(dtype).reshape(-1)
                if len(self.cache) > 3:
                    self.cache.popitem(last=False)
            self.cache.move_to_end(key)
            ticks = self.cache[key]
            lo, hi = np.searchsorted(ticks["time"], [first, stop])
            selected = ticks[lo:hi]
            yield from zip(selected["time"].tolist(), selected["bid"].tolist(), selected["ask"].tolist())
