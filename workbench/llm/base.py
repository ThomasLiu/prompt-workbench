"""LLM 适配器公共类型。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class LLMError(RuntimeError):
    """kind: unavailable | timeout | not_configured | bad_request"""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str | None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_cny: float = 0.0


class RewriteAdapter:
    def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        max_tokens: int | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> LLMResult:  # pragma: no cover - 接口
        raise NotImplementedError


class CaptionAdapter:
    def caption(
        self,
        *,
        image_bytes: bytes,
        mime: str,
        system: str,
        user_text: str,
        max_tokens: int | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> LLMResult:  # pragma: no cover - 接口
        raise NotImplementedError
