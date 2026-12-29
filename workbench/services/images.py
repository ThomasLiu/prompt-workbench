"""上传文件（图片）校验、去重、存储与安全读回。"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from ..api.errors import ApiError, not_found
from ..config import Settings
from ..db import tx
from ..util import (
    MIME_EXT,
    image_dimensions,
    now_iso,
    safe_join_inside,
    sha256_bytes,
    sniff_image_mime,
    write_file_0600,
)

ALLOWED_EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
ALLOWED_MIME = {"image/png", "image/jpeg", "image/webp"}
ALLOWED_PURPOSES = {"img2prompt", "edit_ref"}


def upload_row_to_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": d["id"],
        "upload_id": d["id"],
        "sha256": d["sha256"],
        "mime": d["mime"],
        "bytes": d["bytes"],
        "width": d["width"],
        "height": d["height"],
        "purpose": d["purpose"],
        "created_at": d["created_at"],
        "last_used_at": d["last_used_at"],
        "url": "/api/uploads/%d/file" % int(d["id"]),
    }


def validate_image_upload(filename: str, content: bytes, settings: Settings) -> tuple[str, str]:
    """返回 (mime, ext)；不合法抛 ApiError(413/415)。"""
    max_bytes = int(settings.config.get("upload_max_bytes", 10 * 1024 * 1024))
    if len(content) == 0:
        raise ApiError(415, "unsupported_media_type", "文件为空", {"allowed": sorted(ALLOWED_MIME)})
    if len(content) > max_bytes:
        raise ApiError(
            413,
            "file_too_large",
            "文件超过大小上限（%d MB）" % (max_bytes // (1024 * 1024)),
            {"max_bytes": max_bytes, "bytes": len(content)},
        )
    ext = Path(filename or "").suffix.lower()
    ext_mime = ALLOWED_EXT_MIME.get(ext)
    if not ext_mime:
        raise ApiError(
            415,
            "unsupported_media_type",
            "不支持的文件类型（仅 png/jpg/jpeg/webp）",
            {"allowed": sorted(ALLOWED_MIME), "ext": ext},
        )
    sniffed = sniff_image_mime(content)
    if sniffed is None or sniffed not in ALLOWED_MIME:
        raise ApiError(
            415,
            "unsupported_media_type",
            "文件内容不是受支持的图片（魔数校验失败）",
            {"allowed": sorted(ALLOWED_MIME)},
        )
    if sniffed != ext_mime:
        raise ApiError(
            415,
            "unsupported_media_type",
            "扩展名与图片内容类型不一致",
            {"ext_mime": ext_mime, "sniffed": sniffed},
        )
    return sniffed, MIME_EXT[sniffed]


def create_upload(
    conn: sqlite3.Connection,
    settings: Settings,
    filename: str,
    content: bytes,
    purpose: str,
) -> tuple[dict[str, Any], bool]:
    """返回 (upload dict, deduplicated)。"""
    if purpose not in ALLOWED_PURPOSES:
        raise ApiError(422, "validation_error", "purpose 非法", {"allowed": sorted(ALLOWED_PURPOSES)})
    mime, ext = validate_image_upload(filename, content, settings)
    sha = sha256_bytes(content)
    ts = now_iso()
    existing = conn.execute("SELECT * FROM uploads WHERE sha256=?", (sha,)).fetchone()
    if existing:
        with tx(conn):
            conn.execute("UPDATE uploads SET last_used_at=? WHERE id=?", (ts, int(existing["id"])))
        row = conn.execute("SELECT * FROM uploads WHERE id=?", (int(existing["id"]),)).fetchone()
        return upload_row_to_dict(row), True
    width, height = image_dimensions(content, mime)
    rel_path = "uploads/%s.%s" % (sha, ext)
    target = settings.uploads_dir / ("%s.%s" % (sha, ext))
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(settings.uploads_dir), 0o700)
    except OSError:
        pass
    if not target.exists():
        write_file_0600(target, content)
    with tx(conn):
        cur = conn.execute(
            """INSERT INTO uploads(sha256, rel_path, mime, bytes, width, height, purpose, last_used_at, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (sha, rel_path, mime, len(content), width, height, purpose, ts, ts),
        )
        upload_id = int(cur.lastrowid)
    row = conn.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
    return upload_row_to_dict(row), False


def get_upload(conn: sqlite3.Connection, upload_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM uploads WHERE id=?", (int(upload_id),)).fetchone()
    if not row:
        raise not_found("上传文件不存在", "upload_not_found")
    return row


def resolve_upload_path(settings: Settings, row: sqlite3.Row | dict) -> Path:
    try:
        path = safe_join_inside(settings.home, str(row["rel_path"]))
    except ValueError:
        raise ApiError(400, "invalid_path", "文件路径越界")
    if not path.is_file():
        raise not_found("上传文件已丢失", "upload_file_missing")
    return path


def pending_counts(conn: sqlite3.Connection) -> dict[str, int]:
    out: dict[str, int] = {}
    for table, key in (
        ("prompts", "prompts"),
        ("prompt_versions", "versions"),
        ("generations", "generations"),
        ("uploads", "uploads"),
        ("img2prompt_runs", "img2prompt_runs"),
        ("chat_threads", "threads"),
    ):
        out[key] = int(conn.execute("SELECT COUNT(*) AS c FROM %s" % table).fetchone()["c"])
    return out
