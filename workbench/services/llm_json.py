"""LLM 输出 JSON 容错解析（剥 ```json 围栏 / 取首个 JSON 对象）。"""

from __future__ import annotations

import json
from typing import Any


def extract_json_object(text: str | None) -> dict[str, Any] | None:
    if not isinstance(text, str):
        return None
    s = text.strip()
    if not s:
        return None
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    try:
        val = json.loads(s)
        if isinstance(val, dict):
            return val
    except Exception:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            val = json.loads(s[start : end + 1])
            if isinstance(val, dict):
                return val
        except Exception:
            pass
    return None
