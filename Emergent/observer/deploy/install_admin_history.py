"""Install the one preverified admin archive once. No overwrite, no web-facing import API."""
from contextlib import closing
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import NamedTemporaryFile


ARCHIVE = "9cf1dee04de290405fa93335711f3656cdb0f15d590590fa1a5674762c8ffde0"
DATABASE = "da073309e37ef5026821b65fde1ab7e9217196de397064d051e236b3b67d8961"


def digest(path):
    h = sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda:src.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def install(root, catalog):
    stage = root / ".admin-seed-20261229"
    final = root / "owner-0.sqlite3"
    if final.exists() or not stage.is_dir():
        return
    if any(Path(str(final) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise RuntimeError("管理员数据目录已有未处理的事务文件")
    parts = [stage / str(n) for n in range(24)]
    with NamedTemporaryFile(dir=stage) as zipped:
        for part in parts:
            with part.open("rb") as src:
                shutil.copyfileobj(src, zipped)
        zipped.flush()
        if digest(Path(zipped.name)) != ARCHIVE:
            raise ValueError("迁移包校验失败")
        with NamedTemporaryFile(dir=root) as target:
            with gzip.open(zipped.name,"rb") as src:
                shutil.copyfileobj(src, target)
            target.flush()
            os.fsync(target.fileno())
            p = Path(target.name)
            if digest(p) != DATABASE:
                raise ValueError("迁移数据库与审核版本不符")
            with closing(sqlite3.connect(p.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("数据库完整性校验失败")
                public = [json.loads(r[0]) for r in db.execute("SELECT body FROM admin_publications ORDER BY ordinal")]
                if len(public) != 13 or public != json.loads(catalog.read_text(encoding="utf-8")):
                    raise ValueError("线上公开快照已变化，已中止迁移")
                closed = db.execute("SELECT count(*) FROM trades WHERE closed IS NOT NULL").fetchone()[0]
                if closed != sum(e["reports"]["day"]["summary"]["count"] for e in public):
                    raise ValueError("平仓数未对齐")
            os.link(p, final)
    print("Verified managed history: accounts=%d closed=%d" % (len(public), closed))
    for part in parts:
        part.unlink()
    stage.rmdir()


if __name__ == "__main__":
    install(Path(sys.argv[1]).resolve(), Path(sys.argv[2]))
