"""Probe release storage shared by admin uploads, downloads and terminal checks."""

import hashlib
import re
from time import time

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response


MAX_PROBE_BYTES = 8 * 1024 * 1024
PROBE_SIGNATURES = {"mt4": b"EX-\x02", "mt5": b"EX5\x02"}


def version_text(release):
    return f"{release // 100}.{release % 100:02d}"


def probe_file(artifacts, platform):
    if platform not in PROBE_SIGNATURES:
        raise HTTPException(404, "不支持的探针平台")
    return artifacts / f"ObserverPublicHistory.ex{platform[-1]}"


def bundled_version(artifacts):
    source = (artifacts / "ObserverPublicHistory.mqh").read_text(encoding="utf-8-sig")
    match = re.search(r"^#define PROBE_VERSION (\d+)$", source, re.MULTILINE)
    if not match:
        raise HTTPException(503, "探针版本暂不可用")
    return int(match[1])


def current_release(db, artifacts, platform):
    file = probe_file(artifacts, platform)
    bundled = bundled_version(artifacts)
    row = db.execute("""SELECT version,sha256,length(content) AS size,uploaded_at FROM observer_probe_releases
                        WHERE platform=? ORDER BY version DESC LIMIT 1""", (platform,)).fetchone()
    if row and row["version"] >= bundled:
        return {**dict(row), "available": True, "source": "后台上传"}
    return {"version": bundled, "available": file.is_file(), "source": "随站发布", "uploaded_at": None,
            "sha256": None, "size": file.stat().st_size if file.is_file() else None}


def upload_release(db, artifacts, platform, version, data):
    probe_file(artifacts, platform)
    match = re.fullmatch(r"v?(0|[1-9]\d{0,3})\.(\d{2})", version.strip(), re.ASCII)
    if not match:
        raise HTTPException(422, "请输入编译时的版本号，例如 1.11")
    if len(data) < 1024 or not data.startswith(PROBE_SIGNATURES[platform]):
        raise HTTPException(422, f"请选择有效的编译包 {platform.upper()}（EX{platform[-1]}）")
    release = int(match[1]) * 100 + int(match[2])
    sha256 = hashlib.sha256(data).hexdigest()
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = current_release(db, artifacts, platform)
        if current["version"] == release and current["sha256"] == sha256:
            return current
        if release <= current["version"]:
            raise HTTPException(409, f"新版本须高于当前版本 {version_text(current['version'])}")
        db.execute("INSERT INTO observer_probe_releases VALUES (?,?,?,?,?)",
                   (platform, release, sha256, data, int(time())))
    return current_release(db, artifacts, platform)


def download_release(db, artifacts, platform):
    file = probe_file(artifacts, platform)
    current = current_release(db, artifacts, platform)
    if not current["available"]:
        raise HTTPException(503, "探针编译包暂不可用")
    if current["source"] == "后台上传":
        row = db.execute("SELECT content FROM observer_probe_releases WHERE platform=? AND version=?",
                         (platform, current["version"])).fetchone()
        return Response(row["content"], media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{file.name}"'})
    return FileResponse(file, media_type="application/octet-stream", filename=file.name)
