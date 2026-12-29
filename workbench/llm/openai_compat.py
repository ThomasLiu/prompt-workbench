"""OpenAI 兼容端点适配器（对话改写 / 反推提示词），按工作台模型配置与密钥后端调用。

- 模型来自 model_configs（backend_kind=openai_compat，能力含 chat_rewrite / img2prompt）。
- 密钥经 SecretBackend 读取；未配置时抛 LLMError('not_configured')，不发起任何网络请求、不静默降级。
- 密钥绝不落库/落日志/返回前端。
"""

from __future__ import annotations

from typing import Any

import httpx

from ..config import Settings
from ..secrets import SecretBackend, secret_get
from ..services.models import model_display, model_secret_names_from
from ..util import redact
from .base import LLMError, LLMResult


def chat_url(base_url: str) -> str:
    b = base_url.rstrip("/")
    if b.endswith("/chat/completions"):
        return b
    return b + "/chat/completions"


class OpenAICompatAdapter:
    def __init__(self, model: dict[str, Any], secrets: SecretBackend, *, settings: Settings | None = None):
        self.model = model
        self.secrets = secrets
        self.settings = settings
        self.backend = model.get("backend_config") or {}

    def _cost(self, tokens_in: int | None, tokens_out: int | None) -> float:
        cin = float(self.backend.get("cost_cny_per_1k_in", 0.01))
        cout = float(self.backend.get("cost_cny_per_1k_out", 0.03))
        val = (int(tokens_in or 0) / 1000.0) * cin + (int(tokens_out or 0) / 1000.0) * cout
        return round(val, 6)

    def _secret(self) -> tuple[str | None, str | None]:
        names, primary = model_secret_names_from(self.model)
        source = str(self.model.get("secret_source") or "file")
        key = secret_get(self.secrets, primary, source) if primary else None
        return primary, key

    def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout_s: float | None = None,
    ) -> LLMResult:
        cfg = self.backend
        secret_name, key = self._secret()
        display = model_display(self.model)
        if not key:
            raise LLMError(
                "not_configured",
                "模型『%s』未配置密钥 %s（请在 系统配置 → 模型管理 填写密钥）" % (display, secret_name or ""),
            )
        base_url = str(cfg.get("base_url") or "").strip()
        if not base_url:
            raise LLMError("not_configured", "模型『%s』未配置 base_url" % display)
        url = chat_url(base_url)
        req_model = model or str(self.model.get("model_name") or cfg.get("model") or "")
        req_max = int(max_tokens if max_tokens is not None else cfg.get("max_tokens", 600))
        req_temp = float(temperature if temperature is not None else cfg.get("temperature", 0.1))
        timeout = float(timeout_s if timeout_s is not None else cfg.get("timeout_s", 45))
        headers = {
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        }
        body = {
            "model": req_model,
            "messages": messages,
            "max_tokens": req_max,
            "temperature": req_temp,
        }
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as hc:
                resp = hc.post(url, json=body, headers=headers)
        except httpx.TimeoutException:
            raise LLMError("timeout", "模型『%s』请求超时（%ss）" % (display, timeout))
        except Exception as e:  # noqa: BLE001
            raise LLMError("unavailable", "无法连接模型『%s』端点：%s" % (display, type(e).__name__))
        if resp.status_code >= 400:
            snippet = redact(resp.text[:300], [key], 200)
            raise LLMError(
                "unavailable",
                "模型『%s』端点返回 HTTP %d：%s" % (display, resp.status_code, snippet),
                status=resp.status_code,
            )
        try:
            data = resp.json()
        except Exception:
            raise LLMError("unavailable", "模型『%s』响应不是合法 JSON" % display)
        try:
            content = data["choices"][0]["message"]["content"]
        except Exception:
            raise LLMError("unavailable", "模型『%s』响应缺少 choices[0].message.content" % display)
        if isinstance(content, list):
            content = "".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tin = usage.get("prompt_tokens")
        tout = usage.get("completion_tokens")
        tin_i = int(tin) if isinstance(tin, (int, float)) else None
        tout_i = int(tout) if isinstance(tout, (int, float)) else None
        return LLMResult(
            text=str(content or ""),
            provider="openai_compat",
            model=str(data.get("model") or req_model),
            tokens_in=tin_i,
            tokens_out=tout_i,
            cost_cny=self._cost(tin_i, tout_i),
        )

    def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        max_tokens: int | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> LLMResult:
        full: list[dict[str, Any]] = []
        if system:
            full.append({"role": "system", "content": system})
        full.extend(messages or [])
        return self.chat(messages=full, model=model, max_tokens=max_tokens, timeout_s=timeout_s)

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
    ) -> LLMResult:
        import base64

        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = "data:%s;base64,%s" % (mime, b64)
        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ]
        return self.chat(messages=messages, model=model, max_tokens=max_tokens, timeout_s=timeout_s)


def make_rewrite_adapter(settings: Settings, model: dict[str, Any], secrets: SecretBackend | None = None):
    secrets = secrets or settings.secrets
    kind = str(model.get("backend_kind") or "")
    if kind == "openai_compat":
        return OpenAICompatAdapter(model, secrets, settings=settings)
    if kind == "anthropic_proxy":
        from .anthropic_proxy import AnthropicProxyAdapter

        return AnthropicProxyAdapter(settings, model, secrets)
    raise LLMError("not_configured", "模型『%s』不支持对话改写（%s）" % (model_display(model), kind))


def make_caption_adapter(settings: Settings, model: dict[str, Any], secrets: SecretBackend | None = None):
    secrets = secrets or settings.secrets
    kind = str(model.get("backend_kind") or "")
    if kind == "openai_compat":
        return OpenAICompatAdapter(model, secrets, settings=settings)
    raise LLMError("not_configured", "模型『%s』不支持反推提示词（%s）" % (model_display(model), kind))
