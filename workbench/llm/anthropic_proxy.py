"""本机 cc-switch 代理（Anthropic 兼容 Messages API）适配器。

- base_url 取 env ANTHROPIC_BASE_URL（优先）或配置 llm.base_url（默认 http://127.0.0.1:15721）。
- token 只从进程环境 ANTHROPIC_AUTH_TOKEN（或 ANTHROPIC_API_KEY）读，仅放内存请求头，不落库/不落日志/不返回前端。
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from ..config import Settings
from ..util import redact
from .base import LLMError, LLMResult


def resolve_base_url(settings: Settings) -> str:
    return str(os.environ.get("ANTHROPIC_BASE_URL") or settings.llm_config().get("base_url") or "").strip()


def resolve_token() -> str | None:
    tok = os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY") or ""
    tok = tok.strip()
    return tok or None


def messages_url(base_url: str) -> str:
    b = base_url.rstrip("/")
    if b.endswith("/v1/messages"):
        return b
    if b.endswith("/v1"):
        return b + "/messages"
    return b + "/v1/messages"


class AnthropicProxyAdapter:
    def __init__(self, settings: Settings, client_factory=None):
        self.settings = settings
        self._client_factory = client_factory

    def _cost(self, tokens_in: int | None, tokens_out: int | None) -> float:
        cfg = self.settings.llm_config()
        cin = float(cfg.get("cost_cny_per_1k_in", 0.002))
        cout = float(cfg.get("cost_cny_per_1k_out", 0.008))
        val = (int(tokens_in or 0) / 1000.0) * cin + (int(tokens_out or 0) / 1000.0) * cout
        return round(val, 6)

    def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        max_tokens: int | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> LLMResult:
        cfg = self.settings.llm_config()
        base_url = resolve_base_url(self.settings)
        if not base_url:
            raise LLMError("not_configured", "未配置本机 LLM 代理地址（ANTHROPIC_BASE_URL / 配置 llm.base_url）")
        token = resolve_token()
        url = messages_url(base_url)
        req_model = model or str(cfg.get("model") or "claude-sonnet-5")
        req_max = int(max_tokens if max_tokens is not None else cfg.get("max_tokens", 1200))
        timeout = float(timeout_s if timeout_s is not None else cfg.get("timeout_s", 60))
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        }
        if token:
            headers["Authorization"] = "Bearer " + token
        body: dict[str, Any] = {
            "model": req_model,
            "max_tokens": req_max,
            "messages": messages,
        }
        if system:
            body["system"] = system
        try:
            if self._client_factory is not None:
                hc = self._client_factory(timeout=timeout)
                own = True
            else:
                hc = httpx.Client(timeout=timeout, follow_redirects=False)
                own = True
            try:
                resp = hc.post(url, json=body, headers=headers)
            finally:
                if own:
                    hc.close()
        except httpx.TimeoutException:
            raise LLMError("timeout", "LLM 代理请求超时（%ss）" % timeout)
        except Exception as e:  # noqa: BLE001
            secret_vals = [token] if token else []
            detail = redact(str(e), secret_vals, 200)
            raise LLMError("unavailable", "无法连接本机 LLM 代理：%s" % (type(e).__name__ if not detail else detail))
        secret_vals = [token] if token else []
        if resp.status_code >= 400:
            snippet = redact(resp.text[:300], secret_vals, 200)
            raise LLMError(
                "unavailable",
                "LLM 代理返回 HTTP %d：%s" % (resp.status_code, snippet),
                status=resp.status_code,
            )
        try:
            data = resp.json()
        except Exception:
            raise LLMError("unavailable", "LLM 代理响应不是合法 JSON")
        texts: list[str] = []
        content = data.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    texts.append(str(block.get("text") or ""))
        elif isinstance(content, str):
            texts.append(content)
        if not texts and isinstance(data.get("choices"), list):
            # 容错：某些兼容代理返回 OpenAI 格式
            try:
                first = data["choices"][0]
                texts.append(str(first["message"]["content"]))
            except Exception:
                pass
        if not texts:
            raise LLMError("unavailable", "LLM 代理响应中没有文本内容")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tin = usage.get("input_tokens")
        tout = usage.get("output_tokens")
        if tin is None and usage.get("prompt_tokens") is not None:
            tin = usage.get("prompt_tokens")
        if tout is None and usage.get("completion_tokens") is not None:
            tout = usage.get("completion_tokens")
        tin_i = int(tin) if isinstance(tin, (int, float)) else None
        tout_i = int(tout) if isinstance(tout, (int, float)) else None
        return LLMResult(
            text="\n".join(texts),
            provider="anthropic_proxy",
            model=str(data.get("model") or req_model),
            tokens_in=tin_i,
            tokens_out=tout_i,
            cost_cny=self._cost(tin_i, tout_i),
        )
