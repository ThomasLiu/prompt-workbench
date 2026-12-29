"""轻量工具：时间、哈希、脱敏、图片头解析、路径安全。"""

from __future__ import annotations

import hashlib
import os
import re
import struct
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 兜底
    TZ = timezone(timedelta(hours=8))


def now_dt() -> datetime:
    return datetime.now(TZ)


def now_iso() -> str:
    return now_dt().isoformat(timespec="seconds")


def now_iso_precise() -> str:
    return now_dt().isoformat(timespec="microseconds")


def today_str() -> str:
    return now_dt().date().isoformat()


def day_str(dt: datetime | str) -> str:
    if isinstance(dt, str):
        dt = parse_iso(dt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ).date().isoformat()


def parse_iso(s: str) -> datetime:
    txt = str(s)
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    dt = datetime.fromisoformat(txt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt


def date_days_ago(days: int) -> str:
    return (now_dt().date() - timedelta(days=int(days))).isoformat()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(positive: str, negative: str) -> str:
    return hashlib.sha256(("%s\x00%s" % (positive or "", negative or "")).encode("utf-8")).hexdigest()


def truncate(text: str | None, limit: int = 500) -> str:
    s = "" if text is None else str(text)
    return s if len(s) <= limit else s[:limit] + "…"


def redact(text: str | None, secrets: list[str] | tuple[str, ...] = (), limit: int = 500) -> str:
    """脱敏：secret 原值、Bearer、sk-、key=、URL query 一律打码；再截断。"""
    if text is None:
        return ""
    s = str(text)
    for sec in secrets or ():
        if sec and len(str(sec)) >= 4:
            s = s.replace(str(sec), "***")
    s = re.sub(r"(?i)(bearer)\s+[A-Za-z0-9._~+/=\-]{4,}", r"\1 ***", s)
    s = re.sub(r"sk-[A-Za-z0-9_\-]{6,}", "sk-***", s)
    s = re.sub(
        r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|authorization|password|secret|token|key)\b(\s*[=:]\s*)[^\s,;&\"']+",
        r"\1\2***",
        s,
    )
    s = re.sub(r"(https?://[^\s?\"'<>]+)\?[^\s\"'<>]+", r"\1?***", s)
    s = re.sub(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+", "data:image/***;base64,***", s)
    s = redact_long_random(s)
    return truncate(s, limit)


def redact_long_random(text: str) -> str:
    # 40+ 位且同时含大小写与数字的随机串（base64/urlsafe token）打码；避免误伤普通路径/单词
    pattern = (
        r"(?<![\w/])(?=[A-Za-z0-9_\-+/=]{40,}\b)"
        r"(?=[A-Za-z0-9_\-+/=]*[a-z])(?=[A-Za-z0-9_\-+/=]*[A-Z])(?=[A-Za-z0-9_\-+/=]*[0-9])"
        r"[A-Za-z0-9_\-+/=]{40,}\b"
    )
    return re.sub(pattern, "***", text)


def mask_secret_values(text: str, value: str | None) -> str:
    if value and len(value) >= 4 and value in text:
        return text.replace(value, "***")
    return text


# ---------------- 图片魔数与尺寸 ----------------

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"


def sniff_image_mime(data: bytes) -> str | None:
    if data.startswith(PNG_MAGIC):
        return "image/png"
    if data.startswith(JPEG_MAGIC):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def image_dimensions(data: bytes, mime: str | None = None) -> tuple[int | None, int | None]:
    mime = mime or sniff_image_mime(data)
    try:
        if mime == "image/png" and len(data) >= 24:
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h)
        if mime == "image/jpeg":
            return _jpeg_size(data)
        if mime == "image/webp":
            return _webp_size(data)
    except Exception:
        pass
    return None, None


def _jpeg_size(data: bytes) -> tuple[int | None, int | None]:
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return int(w), int(h)
        i += 2 + seg_len
    return None, None


def _webp_size(data: bytes) -> tuple[int | None, int | None]:
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return w, h
    if chunk == b"VP8 " and len(data) >= 30:
        w = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        h = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return w, h
    if chunk == b"VP8L" and len(data) >= 25:
        bits = int.from_bytes(data[21:25], "little")
        w = 1 + (bits & 0x3FFF)
        h = 1 + ((bits >> 14) & 0x3FFF)
        return w, h
    return None, None


# ---------------- 路径安全 ----------------
def safe_join_inside(base: Path, rel_path: str) -> Path:
    """把相对路径解析在 base 之内；越界抛 ValueError。"""
    if not rel_path or os.path.isabs(rel_path) or ".." in Path(rel_path).parts:
        raise ValueError("path escapes base")
    base_real = os.path.realpath(str(base))
    target = os.path.realpath(str(base / rel_path))
    if target != base_real and not target.startswith(base_real + os.sep):
        raise ValueError("path escapes base")
    return Path(target)


def write_file_0600(path: Path, data: bytes) -> None:
    """原子写 0600：同目录临时文件（O_EXCL）+ fsync + chmod + replace；失败清理临时文件、不破坏旧文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.tmp.%d.%s" % (path.name, os.getpid(), os.urandom(6).hex()))
    created = False
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(str(tmp), 0o600)
        os.replace(str(tmp), str(path))
        created = False
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if created:
            try:
                os.unlink(str(tmp))
            except OSError:
                pass


def dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total
