"""Anthropic 兼容 Messages API 适配器（对话改写），按工作台模型配置与密钥后端调用。

- base_url 来自模型 backend_config.base_url；密钥经 SecretBackend 读取（不读进程环境变量）。
- 未配置密钥时抛 LLMError('not_configured')，不发起任何网络请求、不静默降级。
"""

from __future__ import annotations

from typing import Any

import httpx

from ..config import Settings
from ..secrets import SecretBackend, secret_get
from ..services.models import model_display, model_secret_names_from
from ..util import redact
from .base import LLMError, LLMResult


def messages_url(base_url: str) -> str:
    b = base_url.rstrip("/")
    if b.endswith("/v1/messages"):
        return b
    if b.endswith("/v1"):
        return b + "/messages"
    return b + "/v1/messages"


class AnthropicProxyAdapter:
    def __init__(
        self,
        settings: Settings,
        model: dict[str, Any] | None = None,
        secrets: SecretBackend | None = None,
        client_factory=None,
    ):
        self.settings = settings
        self.model = model or {}
        self.secrets = secrets or settings.secrets
        self.backend = self.model.get("backend_config") or {}
        self._client_factory = client_factory

    def _cost(self, tokens_in: int | None, tokens_out: int | None) -> float:
        cin = float(self.backend.get("cost_cny_per_1k_in", 0.002))
        cout = float(self.backend.get("cost_cny_per_1k_out", 0.008))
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
        display = model_display(self.model) if self.model else "anthropic_proxy"
        base_url = str(self.backend.get("base_url") or "").strip()
        if not base_url:
            raise LLMError("not_configured", "模型『%s』未配置 base_url" % display)
        _names, primary = model_secret_names_from(self.model) if self.model else ([], None)
        source = str(self.model.get("secret_source") or "file") if self.model else "file"
        token = secret_get(self.secrets, primary, source) if primary else None
        if not token:
            raise LLMError(
                "not_configured",
                "模型『%s』未配置密钥 %s（请在 系统配置 → 模型管理 填写密钥）" % (display, primary or ""),
            )
        url = messages_url(base_url)
        req_model = model or str(self.model.get("model_name") or self.backend.get("model") or "")
        req_max = int(max_tokens if max_tokens is not None else self.backend.get("max_tokens", 1200))
        timeout = float(timeout_s if timeout_s is not None else self.backend.get("timeout_s", 60))
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
            "Authorization": "Bearer " + token,
        }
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
            raise LLMError("timeout", "模型『%s』请求超时（%ss）" % (display, timeout))
        except Exception as e:  # noqa: BLE001
            detail = redact(str(e), [token], 200)
            raise LLMError("unavailable", "无法连接模型『%s』端点：%s" % (display, type(e).__name__ if not detail else detail))
        if resp.status_code >= 400:
            snippet = redact(resp.text[:300], [token], 200)
            raise LLMError(
                "unavailable",
                "模型『%s』端点返回 HTTP %d：%s" % (display, resp.status_code, snippet),
                status=resp.status_code,
            )
        try:
            data = resp.json()
        except Exception:
            raise LLMError("unavailable", "模型『%s』响应不是合法 JSON" % display)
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
            raise LLMError("unavailable", "模型『%s』响应中没有文本内容" % display)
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
