"""Receive initial-history exports from the local MetaTrader common directory."""

from contextlib import closing
import logging
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from time import monotonic

from public_history import InitialAccountUnavailable, import_public_history
from storage import connect


EXPORT_NAME = re.compile(r"MT[45]_\d+_initial_\d{8}_\d{6}_\d+\.csv")
HISTORY_LIMIT = 80 * 1024 * 1024
LOGGER = logging.getLogger(__name__)


def common_inbox():
    appdata = os.environ.get("APPDATA")
    return (Path(appdata) / "MetaQuotes" / "Terminal" / "Common" / "Files" / "ObserverWorkbench" / "initial"
            if appdata else None)


def write_receipt(path, state, message):
    receipt = path.with_suffix(".csv.result")
    output = NamedTemporaryFile(mode="w", encoding="utf-8", newline="\r\n", dir=receipt.parent,
                                suffix=".tmp", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(state + "\n" + " ".join(message.splitlines())[:450] + "\n")
        temporary.replace(receipt)
    finally:
        temporary.unlink(missing_ok=True)


def import_file(path, open_db):
    if path.stat().st_size > HISTORY_LIMIT:
        raise ValueError("历史包超过单次 80 MiB 导入限制，已保留原始导出")
    with path.open("rb") as file:
        data = file.read(HISTORY_LIMIT + 1)
    if not data or len(data) > HISTORY_LIMIT:
        raise ValueError("历史包为空或超过单次导入限制，已保留原始导出")
    with closing(open_db()) as db:
        return import_public_history(db, None, data)


class HistoryInbox:
    def __init__(self, directory, open_db=connect):
        self.directory = Path(directory)
        self.open_db = open_db
        self.retry_at = {}

    def poll(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        files = sorted(path for path in self.directory.glob("*.csv") if EXPORT_NAME.fullmatch(path.name))
        self.retry_at = {path: time for path, time in self.retry_at.items() if path in files}
        for path in files:
            if monotonic() < self.retry_at.get(path, 0) or path.is_symlink():
                continue
            try:
                self.receive(path)
            except (OSError, sqlite3.OperationalError):
                self.retry_at[path] = monotonic() + 5
                LOGGER.exception("Retrying queued initial-history file %s", path.name)

    def receive(self, path):
        try:
            result = import_file(path, self.open_db)
        except InitialAccountUnavailable as error:
            write_receipt(path, "WAIT", str(error))
            self.retry_at[path] = monotonic() + 10
            return
        except (ValueError, TypeError, OverflowError, sqlite3.IntegrityError) as error:
            write_receipt(path, "ERROR", f"自动导入失败：{error}")
        else:
            unmatched = result.get("unmatched_deals", 0)
            detail = f"，{unmatched} 笔成交缺少开仓记录" if unmatched else ""
            if any(result.values()):
                message = f"工作台已导入 {result['trades']} 笔交易、{result['cash']} 条流水{detail}，统计已排队"
            else:
                message = "工作台已确认，此历史包已导入"
            write_receipt(path, "OK", message)
        path.unlink(missing_ok=True)

    def run(self, stop):
        while not stop.is_set():
            try:
                self.poll()
            except OSError:
                LOGGER.exception("Could not read the local initial-history queue")
            stop.wait(2)
