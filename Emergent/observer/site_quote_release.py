"""Apply a private market-data package using a short-lived deployment grant."""

import asyncio
from contextlib import closing
from hashlib import file_digest, sha256
from hmac import compare_digest
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tarfile
from threading import Thread
from time import time

from fastapi import APIRouter, HTTPException, Request

from collectors.align_reference_clocks import SHARED_SOURCES


CHUNK = 24 * 1024 * 1024
MAX_ARCHIVE = 4_500_000_000
MAX_RAW = 10_500_000_000
DATASETS = {name: quote_symbol for name, _, quote_symbol, _ in SHARED_SOURCES}
MARKER = "quote-library.json"
CURRENT = "quote-library-current"
LOG = logging.getLogger(__name__)


def quote_library_version(root):
    marker = root / CURRENT / MARKER
    if not marker.is_file():
        return ""
    resolved = marker.resolve()
    return sha256(resolved.parent.name.encode() + resolved.read_bytes()).hexdigest()


def unpack_market_data(archive, destination):
    allowed = set(DATASETS) | {MARKER}
    members = set()
    raw_size = 0
    with tarfile.open(archive, "r|*") as package:
        for member in package:
            name = member.name
            partition = re.fullmatch(r"[a-zA-Z0-9_.-]{1,140}\.ticks(?:\.z)?", name)
            if not member.isfile() or (name not in allowed and not partition) or name in members:
                raise ValueError("报价包包含不允许的文件")
            raw_size += member.size
            members.add(name)
            if raw_size > MAX_RAW or len(members) > 240:
                raise ValueError("报价包超过安全的解包范围")
            with package.extractfile(member) as source, (destination / name).open("xb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
    if not allowed <= members:
        raise ValueError("报价包缺少所需数据库")
    metadata = json.loads((destination / MARKER).read_text(encoding="utf-8"))
    if set(metadata["datasets"]) != set(DATASETS) or not re.fullmatch(r"[a-z0-9-]{1,60}", metadata["release"]):
        raise ValueError("报价包的版本或品种清单无效")
    partitions = set()
    for name, expected_symbol in DATASETS.items():
        database = destination / name
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("报价数据库校验失败")
            accounts = db.execute("SELECT id FROM accounts").fetchall()
            if accounts != [(1,)] or any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                                        for table in ("trades", "cash", "snapshots")):
                raise ValueError("报价包不得包含交易账号数据")
            rows = db.execute("SELECT account,symbol,file,first,last,records FROM quote_partitions").fetchall()
            if not rows:
                raise ValueError("报价包中有空的品种数据库")
            for account, symbol, file, first, last, count in rows:
                if (account != 1 or symbol != expected_symbol or file in allowed or file in partitions
                        or file not in members or last < first or count <= 0):
                    raise ValueError("报价分区清单与数据不一致")
                length = (destination / file).stat().st_size
                if file.endswith(".z"):
                    blocks = db.execute("""SELECT first,last,offset,length,records FROM quote_partition_blocks
                                           WHERE file=? ORDER BY offset""", (file,)).fetchall()
                    cursor = seen = 0
                    end = first - 1
                    for lower, upper, pos, size, n in blocks:
                        if lower <= end or upper < lower or pos != cursor or size <= 0 or n <= 0:
                            raise ValueError("压缩报价分区索引不一致")
                        cursor += size
                        seen += n
                        end = upper
                    if not blocks or blocks[0][0] != first or end != last or seen != count or cursor != length:
                        raise ValueError("压缩报价分区大小与记录不一致")
                elif length != 24 * count:
                    raise ValueError("报价分区大小与记录不一致")
                partitions.add(file)
    if members - allowed != partitions:
        raise ValueError("报价包有未引用的分区")
    return metadata


def release_router(prefix, path):
    route = APIRouter(prefix=prefix + "/maintenance/quote-release")
    root = path.resolve()
    grant_file = root / ".quote-release-access.json"
    updating = asyncio.Lock()
    receiving = set()

    def authorize(request):
        token = request.headers.get("authorization", "")
        if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", token):
            raise HTTPException(404)
        try:
            grant = json.loads(grant_file.read_text(encoding="utf-8"))
            if (time() >= int(grant["expires"]) or not re.fullmatch(r"[a-z0-9-]{1,48}", grant["release"])
                    or not compare_digest(grant["sha256"], sha256(token[7:].encode()).hexdigest())):
                raise HTTPException(404)
        except (OSError, KeyError, TypeError, ValueError):
            raise HTTPException(404) from None
        stage = root / (".quote-release-" + grant["release"])
        stage.mkdir(mode=0o700, exist_ok=True)
        return stage

    def receipt(stage):
        state = stage / "state.json"
        return json.loads(state.read_text(encoding="utf-8")) if state.exists() else {"state": "staging"}

    def record(stage, state, **details):
        scratch = stage / "state.tmp"
        scratch.write_text(json.dumps(dict(state=state, **details)), encoding="utf-8")
        scratch.replace(stage / "state.json")

    def layout(stage):
        path = stage / "layout.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def progress(stage, plan):
        if not plan:
            upload = stage / "archive"
            return {"bytes": upload.stat().st_size if upload.exists() else 0}
        parts = sorted(int(p.name) for p in (stage / "parts").iterdir() if p.name.isdigit())
        received = sum(min(plan["block"], plan["size"] - plan["prefix"] - i * plan["block"]) for i in parts)
        return {"bytes": plan["prefix"] + received, "plan": plan, "parts": parts}

    @route.get("")
    async def status(request: Request):
        stage = authorize(request)
        return {**receipt(stage), **progress(stage, layout(stage)),
                "disk_free": shutil.disk_usage(root).free}

    @route.put("/chunk/{offset}")
    async def chunk(offset: int, request: Request):
        stage = authorize(request)
        async with updating:
            if receipt(stage)["state"] != "staging" or layout(stage):
                raise HTTPException(409, "报价包正在校验或已发布")
            content_length = request.headers.get("content-length", "")
            if not re.fullmatch(r"[0-9]{1,8}", content_length) or not 0 < int(content_length) <= CHUNK:
                raise HTTPException(413, "报价包分块大小无效")
            count = int(content_length)
            upload = stage / "archive"
            actual = upload.stat().st_size if upload.exists() else 0
            if offset != actual:
                raise HTTPException(409, detail={"offset": actual})
            if offset + count > MAX_ARCHIVE:
                raise HTTPException(413, "报价包超过允许大小")
            with upload.open("ab") as stream:
                remaining = count
                try:
                    async for data in request.stream():
                        remaining -= len(data)
                        if remaining < 0:
                            raise HTTPException(400, "报价分块长度不符")
                        stream.write(data)
                    if remaining:
                        raise HTTPException(400, "报价分块传输不完整")
                except BaseException:
                    stream.truncate(actual)
                    raise
            return {"bytes": actual + count}

    @route.post("/layout/{size}/{block}")
    async def reserve(size: int, block: int, request: Request):
        stage = authorize(request)
        async with updating:
            if receipt(stage)["state"] != "staging":
                raise HTTPException(409)
            existing = layout(stage)
            if existing:
                if (existing["size"], existing["block"]) != (size, block):
                    raise HTTPException(409)
                return existing
            count = progress(stage, None)["bytes"]
            if not count <= size <= MAX_ARCHIVE or not 1024 * 1024 <= block <= CHUNK:
                raise HTTPException(422)
            if shutil.disk_usage(root).free < 2 * size - count + 350_000_000:
                raise HTTPException(507)
            plan = {"prefix": count, "size": size, "block": block, "count": (size - count + block - 1) // block}
            (stage / "parts").mkdir(exist_ok=True)
            (stage / "layout.json").write_text(json.dumps(plan), encoding="utf-8")
            return plan

    @route.put("/part/{index}")
    async def part(index: int, request: Request):
        stage = authorize(request)
        plan = layout(stage)
        if not plan or not 0 <= index < plan["count"] or receipt(stage)["state"] != "staging":
            raise HTTPException(409)
        start = plan["prefix"] + index * plan["block"]
        length = min(plan["block"], plan["size"] - start)
        if request.headers.get("content-length") != str(length):
            raise HTTPException(422, "报价分块长度不符")
        marker = stage / "parts" / str(index)
        if marker.exists():
            return {"part": index}
        key = stage, index
        if key in receiving:
            raise HTTPException(409)
        receiving.add(key)
        try:
            position = start
            fd = os.open(stage / "archive", os.O_CREAT | os.O_WRONLY, 0o600)
            try:
                os.lseek(fd, start, os.SEEK_SET)
                async for data in request.stream():
                    if position + len(data) > start + length:
                        raise HTTPException(400, "报价分块长度不符")
                    buffer = memoryview(data)
                    while buffer:
                        written = os.write(fd, buffer)
                        if not written:
                            raise IOError("报价分块无法写入")
                        position += written
                        buffer = buffer[written:]
            finally:
                os.close(fd)
            if position != start + length:
                raise HTTPException(400, "报价分块传输不完整")
            marker.touch()
        finally:
            receiving.discard(key)
        return {"part": index}

    def activate(stage, digest):
        archive = stage / "archive"
        target = root / ("quote-library-" + digest[:20])
        temporary = stage / "unpacked"
        next_link = stage / "publish-link"
        try:
            with archive.open("rb") as source:
                if file_digest(source, "sha256").hexdigest() != digest:
                    raise ValueError("报价包校验码与本地文件不一致")
            temporary.mkdir(mode=0o700)
            metadata = unpack_market_data(archive, temporary)
            temporary.rename(target)
            next_link.symlink_to(target, target_is_directory=True)
            os.replace(next_link, root / CURRENT)
            record(stage, "done", version=metadata["release"], datasets=len(DATASETS))
            archive.unlink(missing_ok=True)
        except Exception:
            LOG.exception("Observer market data release failed")
            record(stage, "failed", error="报价包解包、完整性校验或发布失败")
            if temporary.exists():
                shutil.rmtree(temporary)

    @route.post("/commit/{digest}", status_code=202)
    async def commit(digest: str, request: Request):
        stage = authorize(request)
        async with updating:
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise HTTPException(422)
            state = receipt(stage)["state"]
            if state != "staging":
                return {"state": state}
            if not (stage / "archive").is_file():
                raise HTTPException(409, "请先上传报价包")
            plan = layout(stage)
            if plan and progress(stage, plan)["bytes"] != plan["size"]:
                raise HTTPException(409, "报价包仍有分块尚未上传")
            if shutil.disk_usage(root).free < (stage / "archive").stat().st_size + 350_000_000:
                raise HTTPException(507, "服务器剩余空间不足以保留发布前后的报价文件")
            record(stage, "installing")
            Thread(target=activate, args=(stage, digest), daemon=True, name="observer-data-release").start()
            return {"state": "installing"}

    @route.delete("")
    async def revoke(request: Request):
        stage = authorize(request)
        async with updating:
            if receipt(stage)["state"] not in ("done", "failed"):
                raise HTTPException(409)
            grant_file.unlink(missing_ok=True)
        return {"revoked": True}

    return route
