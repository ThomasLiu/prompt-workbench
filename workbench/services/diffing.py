"""提示词 diff：中文按字符、英文/标签按词，输出 opcodes + 统计 + 简单 unified 文本。"""

from __future__ import annotations

import difflib
import re
from typing import Any

# 切块：空白 / 标点串（含中文标点）/ ASCII 词 / 单个中文字符 / 其他单字符
_TOKEN_RE = re.compile(r"\s+|[^\w\s\u4e00-\u9fff]+|[A-Za-z0-9_]+|[\u4e00-\u9fff]|.", re.UNICODE)


def tokenize(text: str | None) -> list[str]:
    return _TOKEN_RE.findall(text or "")


def diff_text(old: str | None, new: str | None) -> dict[str, Any]:
    old = old or ""
    new = new or ""
    a = tokenize(old)
    b = tokenize(new)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    opcodes: list[dict[str, Any]] = []
    added = 0
    removed = 0
    unified_lines: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        old_text = "".join(a[i1:i2])
        new_text = "".join(b[j1:j2])
        opcodes.append(
            {
                "tag": tag,
                "old_start": i1,
                "old_end": i2,
                "new_start": j1,
                "new_end": j2,
                "old_text": old_text,
                "new_text": new_text,
            }
        )
        if tag == "equal":
            if old_text:
                unified_lines.append("  " + old_text)
        elif tag == "delete":
            removed += len(old_text)
            unified_lines.append("- " + old_text)
        elif tag == "insert":
            added += len(new_text)
            unified_lines.append("+ " + new_text)
        elif tag == "replace":
            removed += len(old_text)
            added += len(new_text)
            unified_lines.append("- " + old_text)
            unified_lines.append("+ " + new_text)
    changed = any(op["tag"] != "equal" for op in opcodes)
    return {
        "opcodes": opcodes,
        "stats": {
            "added_chars": added,
            "removed_chars": removed,
            "old_chars": len(old),
            "new_chars": len(new),
            "changed": changed,
        },
        "unified": "\n".join(unified_lines),
        "identical": not changed,
    }


def diff_fields(
    from_data: dict[str, Any], to_data: dict[str, Any]
) -> dict[str, Any]:
    pos = diff_text(from_data.get("positive", ""), to_data.get("positive", ""))
    neg = diff_text(from_data.get("negative", ""), to_data.get("negative", ""))
    return {
        "fields": {
            "positive": {"opcodes": pos["opcodes"], "stats": pos["stats"], "unified": pos["unified"]},
            "negative": {"opcodes": neg["opcodes"], "stats": neg["stats"], "unified": neg["unified"]},
        },
        "identical": bool(pos["identical"] and neg["identical"]),
    }
