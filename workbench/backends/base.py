"""后端适配器公共接口与模板替换。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

EXACT_PLACEHOLDER_RE = re.compile(r"^\{\{([^{}]+)\}\}$")
PLACEHOLDER_RE = re.compile(r"\{\{([^{}]+)\}\}")
SECRET_RE = re.compile(r"\{\{secret:([A-Z0-9_]+)\}\}")


class SecretMissing(RuntimeError):
    def __init__(self, name: str):
        super().__init__("未配置密钥 %s（请在系统配置 → 模型管理 填写密钥：默认本机只读密钥文件，或按模型选用系统钥匙串）" % name)
        self.name = name


@dataclass
class Invocation:
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


def resolve_placeholder(inner: str, ctx: dict[str, Any]) -> Any:
    inner = inner.strip()
    if inner == "positive":
        return ctx.get("positive", "")
    if inner == "negative":
        return ctx.get("negative", "")
    if inner.startswith("param."):
        return (ctx.get("params") or {}).get(inner[len("param.") :])
    if inner.startswith("secret:"):
        name = inner[len("secret:") :]
        secrets = ctx.get("secrets")
        if secrets is None:
            val = None
        else:
            from ..secrets import secret_get

            val = secret_get(secrets, name, str(ctx.get("secret_source") or "file"))
        if not val:
            raise SecretMissing(name)
        return val
    return None


def render_string(template: str, ctx: dict[str, Any]) -> Any:
    m = EXACT_PLACEHOLDER_RE.match(template)
    if m:
        return resolve_placeholder(m.group(1), ctx)

    def _sub(match: re.Match) -> str:
        val = resolve_placeholder(match.group(1), ctx)
        if val is None:
            return ""
        if isinstance(val, bool):
            return "true" if val else "false"
        return str(val)

    return PLACEHOLDER_RE.sub(_sub, template)


def render_template(value: Any, ctx: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return render_string(value, ctx)
    if isinstance(value, dict):
        return {k: render_template(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render_template(v, ctx) for v in value]
    return value


def collect_secret_names(value: Any) -> list[str]:
    names: set[str] = set()

    def _walk(v: Any) -> None:
        if isinstance(v, str):
            names.update(SECRET_RE.findall(v))
        elif isinstance(v, dict):
            for x in v.values():
                _walk(x)
        elif isinstance(v, list):
            for x in v:
                _walk(x)

    _walk(value)
    return sorted(names)


def build_invocation(model_cfg: dict[str, Any], params: dict[str, Any], positive: str, negative: str, refs: list[str] | None = None) -> Invocation:
    kind = model_cfg.get("backend_kind")
    if kind == "paid_imagegen":
        return Invocation(
            kind="paid_imagegen",
            payload={
                "paid_bot": (model_cfg.get("backend_config") or {}).get("paid_bot", "bot-12"),
                "size": params.get("size"),
                "mode": params.get("mode", "t2i"),
                "refs": refs or [],
            },
        )
    if kind == "http_json":
        return Invocation(
            kind="http_json",
            payload={
                "positive": positive,
                "negative": negative,
                "params": params,
                "refs": refs or [],
            },
        )
    if kind == "comfyui":
        return Invocation(kind="comfyui", payload={"positive": positive, "negative": negative, "params": params})
    raise ValueError("未知 backend_kind: %r" % (kind,))
