"""OpenAI 兼容端点适配器（百炼 Qwen-VL 反推 / 备选 LLM）。

- 密钥从工作台密钥库（secrets.env 0600 / Keychain / 可选 env）读取，绝不落库/落日志/返回前端。
- 无密钥时抛 LLMError('not_configured')，不发起任何网络请求、不静默降级。
"""

from __future__ import annotations

import base64
from typing import Any

import httpx

from ..config import Settings
from ..util import redact
from .base import LLMError, LLMResult


def chat_url(base_url: str) -> str:
    b = base_url.rstrip("/")
    if b.endswith("/chat/completions"):
        return b
    return b + "/chat/completions"


class OpenAICompatAdapter:
    def __init__(self, settings: Settings, config_section: str = "vlm"):
        self.settings = settings
        self.section = config_section

    def _cfg(self) -> dict[str, Any]:
        if self.section == "llm":
            return self.settings.llm_config()
        return self.settings.vlm_config()

    def _cost(self, cfg: dict[str, Any], tokens_in: int | None, tokens_out: int | None) -> float:
        cin = float(cfg.get("cost_cny_per_1k_in", 0.01))
        cout = float(cfg.get("cost_cny_per_1k_out", 0.03))
        val = (int(tokens_in or 0) / 1000.0) * cin + (int(tokens_out or 0) / 1000.0) * cout
        return round(val, 6)

    def _secret_name(self, cfg: dict[str, Any]) -> str:
        return str(cfg.get("secret_name") or ("OPENAI_API_KEY" if self.section == "llm" else "DASHSCOPE_API_KEY"))

    def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout_s: float | None = None,
    ) -> LLMResult:
        cfg = self._cfg()
        secret_name = self._secret_name(cfg)
        key = self.settings.secrets.get(secret_name)
        if not key:
            prefix = "未配置百炼密钥" if self.section == "vlm" else "未配置密钥"
            raise LLMError(
                "not_configured",
                "%s %s（请在 $WB_HOME/secrets.env（0600）或 Keychain 配置）" % (prefix, secret_name),
            )
        base_url = str(cfg.get("base_url") or "").strip()
        if not base_url:
            raise LLMError("not_configured", "未配置 %s.base_url" % self.section)
        url = chat_url(base_url)
        req_model = model or str(cfg.get("model") or "")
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
            raise LLMError("timeout", "%s 请求超时（%ss）" % (self.section.upper(), timeout))
        except Exception as e:  # noqa: BLE001
            raise LLMError("unavailable", "无法连接 %s 端点：%s" % (self.section.upper(), type(e).__name__))
        if resp.status_code >= 400:
            snippet = redact(resp.text[:300], [key], 200)
            raise LLMError(
                "unavailable",
                "%s 端点返回 HTTP %d：%s" % (self.section.upper(), resp.status_code, snippet),
                status=resp.status_code,
            )
        try:
            data = resp.json()
        except Exception:
            raise LLMError("unavailable", "%s 响应不是合法 JSON" % self.section.upper())
        try:
            content = data["choices"][0]["message"]["content"]
        except Exception:
            raise LLMError("unavailable", "%s 响应缺少 choices[0].message.content" % self.section.upper())
        if isinstance(content, list):
            content = "".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tin = usage.get("prompt_tokens")
        tout = usage.get("completion_tokens")
        tin_i = int(tin) if isinstance(tin, (int, float)) else None
        tout_i = int(tout) if isinstance(tout, (int, float)) else None
        return LLMResult(
            text=str(content or ""),
            provider="openai_compat:" + self.section,
            model=str(data.get("model") or req_model),
            tokens_in=tin_i,
            tokens_out=tout_i,
            cost_cny=self._cost(cfg, tin_i, tout_i),
        )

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


def make_rewrite_adapter(settings: Settings):
    kind = str(settings.llm_config().get("kind") or "anthropic_proxy")
    if kind == "openai_compat":
        return OpenAICompatAdapter(settings, "llm")
    from .anthropic_proxy import AnthropicProxyAdapter

    return AnthropicProxyAdapter(settings)


def make_caption_adapter(settings: Settings):
    return OpenAICompatAdapter(settings, "vlm")
