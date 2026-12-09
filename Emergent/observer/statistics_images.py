"""Store account statistics screenshots separately from trade reports."""

from datetime import datetime, timezone
from hashlib import sha256

from storage import rows


IMAGE_LIMIT = 12 * 1024 * 1024


def image_type(content):
    if len(content) >= 33 and content.startswith(b"\x89PNG\r\n\x1a\n") and content[12:16] == b"IHDR":
        return "image/png"
    if len(content) >= 16 and content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9"):
        return "image/jpeg"
    if len(content) >= 20 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("请选择有效的 PNG、JPEG 或 WebP 图片")


def list_statistics_images(db, account):
    return rows(db, "SELECT id,name,mime,created FROM statistics_images WHERE account=? ORDER BY id DESC", (account,))


def save_statistics_image(db, account, name, content):
    mime = image_type(content)
    name = "".join(ch for ch in name if ch.isprintable()).strip()[:160] or "统计图"
    digest = sha256(content).hexdigest()
    created = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db:
        saved = db.execute("""INSERT INTO statistics_images(account,name,mime,digest,content,created)
                              VALUES (?,?,?,?,?,?) ON CONFLICT(account,digest) DO NOTHING RETURNING id""",
                           (account, name, mime, digest, content, created)).fetchone()
    return saved is not None
