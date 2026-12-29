"""测试小工具（不发起网络）。"""

from __future__ import annotations

import struct
import time
import zlib


def wait_until(predicate, timeout: float = 8.0, interval: float = 0.02, desc: str = "condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError("等待超时：%s（最后值=%r）" % (desc, last))


def make_png(width: int = 8, height: int = 8, color: tuple[int, int, int] = (90, 120, 200)) -> bytes:
    row = b"\x00" + bytes(color) * width
    raw = row * height

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def make_jpeg_stub(width: int = 16, height: int = 12) -> bytes:
    """足够通过魔数 + SOF 宽高解析的极简 JPEG 字节串（不是可解码图像，仅用于上传校验测试）。"""
    sof = b"\xff\xc0" + struct.pack(">HBHH", 17, 8, height, width) + b"\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    return b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof + b"\xff\xd9"


def make_webp_stub(width: int = 10, height: int = 6) -> bytes:
    """VP8X 头的极简 WebP 容器字节串（用于上传魔数与尺寸解析测试）。"""
    payload = b"\x10\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    chunk = b"VP8X" + struct.pack("<I", len(payload)) + payload
    body = b"WEBP" + chunk
    return b"RIFF" + struct.pack("<I", len(body)) + body
