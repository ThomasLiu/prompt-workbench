"""模型配置：种子读取、校验、脱敏、参数合并与校验（新增模型不改代码）。"""

from __future__ import annotations

import copy
import json
import math
import re
import sqlite3
from typing import Any

from ..api.errors import ApiError, conflict, not_found, unprocessable
from ..db import tx
from ..secrets import (
    SECRET_NAME_RE,
    SECRET_SOURCES,
    SecretStoreError,
    SecretStoreUnavailableError,
    SecretValidationError,
    secret_delete,
    secret_get,
    secret_set,
    secret_status,
)
from ..util import now_iso
from .audit import audit_event

BACKEND_KINDS = ("paid_imagegen", "http_json", "comfyui", "openai_compat", "anthropic_proxy")
IMAGE_BACKEND_KINDS = ("paid_imagegen", "http_json", "comfyui")
TEXT_BACKEND_KINDS = ("openai_compat", "anthropic_proxy")
MODES = ("t2i", "edit")
CAPABILITIES = ("t2i", "edit", "chat_rewrite", "img2prompt")
CAPABILITY_LABELS = {
    "t2i": "生图",
    "edit": "改图",
    "chat_rewrite": "对话改写",
    "img2prompt": "反推提示词",
}
CAPABILITY_DESCRIPTIONS = {
    "t2i": "用提示词生成图片",
    "edit": "上传参考图改图",
    "chat_rewrite": "在提示词详情里和 AI 边聊边改",
    "img2prompt": "上传图片，生成可编辑的提示词草稿",
}
PARAM_TYPES = {
    "string",
    "text",
    "textarea",
    "integer",
    "number",
    "boolean",
    "enum",
    "size",
    "refs",
    "json",
}
RAW_PASSTHROUGH_RESERVED = {"model", "prompt", "positive", "negative", "input", "messages", "image", "images"}
SECRET_PLACEHOLDER_RE = re.compile(r"\{\{secret:([A-Z0-9_]+)\}\}")
PLACEHOLDER_RE = re.compile(r"\{\{([^{}]+)\}\}")
SUSPICIOUS_SECRET_RE = re.compile(r"(?:sk-[A-Za-z0-9_\-]{8,}|(?i:bearer)\s+[A-Za-z0-9._\-]{12,})")
SENSITIVE_HEADERS = {"authorization", "x-api-key", "api-key", "x-auth-token", "token"}
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _json_load(text: str | None, default: Any) -> Any:
    try:
        val = json.loads(text or "")
        return val
    except Exception:
        return default


def _walk_strings(obj: Any, path: str = ""):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_strings(v, f"{path}[{i}]")


def secret_names_in_config(cfg: Any) -> list[str]:
    names: set[str] = set()
    for _path, s in _walk_strings(cfg):
        names.update(SECRET_PLACEHOLDER_RE.findall(s))
    return sorted(names)


def derived_secret_name(model_key: str) -> str:
    return "MODEL_%s_API_KEY" % re.sub(r"[^a-z0-9]", "_", str(model_key or "model")).upper()


def model_secret_names(kind: str, key: str, backend_config: Any) -> tuple[list[str], str | None]:
    """返回 (该模型引用的全部 secret 名, 主 secret 名)。密钥值永远不在这里。"""
    if kind == "paid_imagegen":
        return [], None
    backend = backend_config if isinstance(backend_config, dict) else {}
    explicit = backend.get("secret_name")
    explicit = explicit if isinstance(explicit, str) and SECRET_NAME_RE.match(explicit) else None
    if kind in TEXT_BACKEND_KINDS:
        primary = explicit or derived_secret_name(key)
        return [primary], primary
    placeholders = secret_names_in_config(backend)
    names = sorted(set(placeholders) | ({explicit} if explicit else set()))
    primary = explicit or (placeholders[0] if placeholders else None)
    return names, primary


def model_secret_names_from(model: dict[str, Any]) -> tuple[list[str], str | None]:
    kind = str(model.get("backend_kind") or "")
    if str(model.get("secret_source") or "") == "external":
        return [], None
    names, primary = model_secret_names(kind, str(model.get("key") or ""), model.get("backend_config") or {})
    stored = model.get("secret_name")
    if isinstance(stored, str) and SECRET_NAME_RE.match(stored):
        if stored not in names:
            names = sorted(set(names) | {stored})
        if primary is None:
            primary = stored
    return names, primary


def _secret_source_of(model: dict[str, Any]) -> str:
    kind = str(model.get("backend_kind") or "")
    source = str(model.get("secret_source") or "").strip()
    if source in SECRET_SOURCES:
        return source
    return "external" if kind == "paid_imagegen" else "file"


def required_missing_secrets(model: dict[str, Any], secrets: Any) -> list[str]:
    names, _primary = model_secret_names_from(model)
    if not names or secrets is None:
        return names
    source = _secret_source_of(model)
    missing: list[str] = []
    for n in names:
        st = secret_status(secrets, n, source)
        if not st.configured:
            missing.append(n)
    return missing


def _secret_status_or_conflict(secrets: Any, name: str, source: str, model_key: Any) -> Any:
    """状态查询：区分「未配置」与「存储不可信 / 来源不可用」，后者映射为 409 明确信号。"""
    try:
        return secret_status(secrets, name, source)
    except SecretStoreUnavailableError as e:
        raise conflict(
            "secret_keychain_unavailable",
            str(e),
            {"model_key": model_key, "secret_name": name, "secret_source": source},
        )
    except SecretStoreError as e:
        raise conflict("secret_store_untrusted", str(e), {"model_key": model_key, "secret_name": name})


def _ensure_secret_source_available(secrets: Any, source: str, model_key: Any) -> None:
    if source != "keychain" or secrets is None:
        return
    avail = getattr(secrets, "keychain_available", None)
    if callable(avail):
        ok, reason = avail()
        if not ok:
            raise conflict(
                "secret_keychain_unavailable",
                "系统钥匙串不可用：%s" % reason,
                {"model_key": model_key, "secret_source": "keychain"},
            )


def has_capability(model: dict[str, Any], capability: str) -> bool:
    caps = model.get("capabilities") or {}
    if capability in ("t2i", "edit"):
        return capability in (caps.get("modes") or [])
    if capability in ("chat_rewrite", "img2prompt"):
        return bool(caps.get(capability))
    return False


def model_display(model: dict[str, Any]) -> str:
    return str(model.get("display_name") or model.get("key") or "")


def sanitize_backend_config(cfg: Any) -> tuple[Any, list[str]]:
    """返回 (脱敏后的副本, secret_names)。绝不解析密钥值。"""
    names = secret_names_in_config(cfg)
    clean = copy.deepcopy(cfg)

    def _sanitize(obj: Any) -> Any:
        if isinstance(obj, str):
            if "{{secret:" in obj:
                # 仅保留占位符；若同一串里含疑似明文也打码
                return SUSPICIOUS_SECRET_RE.sub("***", obj)
            return SUSPICIOUS_SECRET_RE.sub("***", obj)
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                if isinstance(v, str) and str(k).lower() in SENSITIVE_HEADERS and v and "{{secret:" not in v:
                    out[k] = "***"
                else:
                    out[k] = _sanitize(v)
            return out
        if isinstance(obj, list):
            return [_sanitize(x) for x in obj]
        return obj

    return _sanitize(clean), names


def parse_model_row(row: sqlite3.Row | dict, *, admin: bool = False, secrets: Any = None) -> dict[str, Any]:
    d = dict(row)
    caps = _json_load(d.get("capabilities_json"), {})
    schema = _json_load(d.get("params_schema_json"), {})
    default_params = _json_load(d.get("default_params_json"), {})
    backend_config = _json_load(d.get("backend_config_json"), {})
    clean_backend, _placeholder_names = sanitize_backend_config(backend_config)
    kind = str(d.get("backend_kind") or "")
    secret_names, primary_secret = model_secret_names(kind, str(d.get("key") or ""), backend_config)
    stored_name = d.get("secret_name")
    if isinstance(stored_name, str) and SECRET_NAME_RE.match(stored_name):
        if stored_name not in secret_names:
            secret_names = sorted(set(secret_names) | {stored_name})
        if primary_secret is None:
            primary_secret = stored_name
    stored_source = d.get("secret_source")
    secret_source = stored_source if stored_source in SECRET_SOURCES else ("external" if kind == "paid_imagegen" else "file")
    if secret_source == "external":
        secret_names, primary_secret = [], None
    secret_configured: bool | None = None
    masked_tail: str | None = None
    if primary_secret is not None and secrets is not None:
        st = _secret_status_or_conflict(secrets, primary_secret, secret_source, d.get("key"))
        secret_configured = bool(st.configured)
        masked_tail = st.masked_tail if st.configured else None
    last_test = None
    if d.get("last_test_json"):
        last_test = _json_load(d.get("last_test_json"), None)
        if isinstance(last_test, dict) and d.get("last_test_at"):
            last_test["tested_at"] = d.get("last_test_at")
    out: dict[str, Any] = {
        "id": int(d["id"]) if d.get("id") is not None else None,
        "key": d["key"],
        "display_name": d.get("display_name") or d["key"],
        "backend_kind": d.get("backend_kind"),
        "enabled": bool(d.get("enabled")),
        "is_default": bool(d.get("is_default")),
        "provider": d.get("provider"),
        "model_name": d.get("model_name"),
        "capabilities": caps if isinstance(caps, dict) else {},
        "capability_tags": [c for c in CAPABILITIES if has_capability({"capabilities": caps if isinstance(caps, dict) else {}}, c)],
        "params_schema": schema if isinstance(schema, dict) else {},
        "default_params": default_params if isinstance(default_params, dict) else {},
        "backend_config": clean_backend if isinstance(clean_backend, dict) else {},
        "secret_names": secret_names,
        "secret_name": primary_secret,
        "secret_source": secret_source,
        "secret_configured": secret_configured,
        "masked_tail": masked_tail,
        "last_test": last_test,
        "provider_config_id": d.get("provider_config_id"),
        "remote_model_id": d.get("remote_model_id"),
        "model_source": d.get("model_source") or "manual",
        "unit_price_cents": (
            int(d["unit_price_cents"]) if d.get("unit_price_cents") is not None else None
        ),
        "price_source": d.get("price_source"),
        "price_updated_at": d.get("price_updated_at"),
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
    }
    return out


def parse_model_row_raw(row: sqlite3.Row | dict) -> dict[str, Any]:
    """内部执行用：保留原始 backend_config（仅含占位符，不含明文密钥）。"""
    m = parse_model_row(row, admin=True)
    m["backend_config"] = _json_load(dict(row).get("backend_config_json"), {})
    return m


def get_model_row(conn: sqlite3.Connection, key: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM model_configs WHERE key=?", (key,)).fetchone()
    if not row:
        raise not_found("模型配置不存在", "model_not_found")
    return row


def get_model(conn: sqlite3.Connection, key: str, *, raw: bool = False, secrets: Any = None) -> dict[str, Any]:
    row = get_model_row(conn, key)
    return parse_model_row_raw(row) if raw else parse_model_row(row, secrets=secrets)


def list_models(conn: sqlite3.Connection, *, secrets: Any = None) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM model_configs ORDER BY is_default DESC, id ASC").fetchall()
    return [parse_model_row(r, secrets=secrets) for r in rows]


def get_default_model(conn: sqlite3.Connection, *, secrets: Any = None) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM model_configs WHERE is_default=1 LIMIT 1").fetchone()
    return parse_model_row(row, secrets=secrets) if row else None


# ---------------------------------------------------------------- 校验
def _invalid(message: str, details: dict | None = None) -> ApiError:
    return unprocessable("model_config_invalid", message, details or {})


def _validate_capabilities(caps: Any, backend_kind: str) -> dict[str, Any]:
    if not isinstance(caps, dict):
        raise _invalid("capabilities 必须是对象")
    out = dict(caps)
    raw_modes = out.get("modes")
    if backend_kind in IMAGE_BACKEND_KINDS:
        if raw_modes is None:
            modes = ["t2i"]
        else:
            if not isinstance(raw_modes, list) or any(m not in MODES for m in raw_modes):
                raise _invalid("capabilities.modes 非法（可选 t2i/edit）")
            modes = list(dict.fromkeys(raw_modes))
        if not modes:
            raise _invalid("生图/改图模型至少需要声明一个 modes（t2i 或 edit）")
        for cap_key in ("chat_rewrite", "img2prompt"):
            val = out.get(cap_key, False)
            if not isinstance(val, bool):
                raise _invalid("capabilities.%s 必须是布尔值" % cap_key)
            if val:
                raise _invalid("%s 不支持 %s 能力" % (backend_kind, cap_key))
            out[cap_key] = False
        out["modes"] = modes
    else:
        if raw_modes is not None:
            if not isinstance(raw_modes, list) or any(m not in MODES for m in raw_modes):
                raise _invalid("capabilities.modes 非法（可选 t2i/edit）")
            if raw_modes:
                raise _invalid("%s 不支持生图/改图模式（capabilities.modes 必须为空）" % backend_kind)
        out["modes"] = []
        for cap_key in ("chat_rewrite", "img2prompt"):
            val = out.get(cap_key, False)
            if not isinstance(val, bool):
                raise _invalid("capabilities.%s 必须是布尔值" % cap_key)
            out[cap_key] = val
        if backend_kind == "openai_compat" and not (out["chat_rewrite"] or out["img2prompt"]):
            raise _invalid("openai_compat 至少需声明 chat_rewrite 或 img2prompt 能力")
        if backend_kind == "anthropic_proxy" and (not out["chat_rewrite"] or out["img2prompt"]):
            raise _invalid("anthropic_proxy 仅支持 chat_rewrite 能力")
    out.setdefault("max_n", 1)
    for bool_key in ("supports_negative", "supports_seed", "supports_refs"):
        out[bool_key] = bool(out.get(bool_key, False))
    try:
        out["max_n"] = int(out["max_n"])
    except Exception:
        raise _invalid("capabilities.max_n 必须是整数")
    if out["max_n"] < 1 or out["max_n"] > 10:
        raise _invalid("capabilities.max_n 必须在 1–10")
    out.setdefault("max_refs", 0)
    try:
        out["max_refs"] = int(out["max_refs"])
    except Exception:
        raise _invalid("capabilities.max_refs 必须是整数")
    if out["max_refs"] < 0 or out["max_refs"] > 16:
        raise _invalid("capabilities.max_refs 必须在 0–16")
    sizes = out.get("sizes", [])
    if sizes is not None and not isinstance(sizes, list):
        raise _invalid("capabilities.sizes 必须是数组")
    for s in sizes or []:
        if not isinstance(s, str):
            raise _invalid("capabilities.sizes 元素必须是字符串")
    return out


def _validate_schema(schema: Any, backend_kind: str) -> dict[str, Any]:
    if not isinstance(schema, dict):
        raise _invalid("params_schema 必须是对象")
    out = copy.deepcopy(schema)
    out.setdefault("version", 1)
    params = out.get("params")
    if not isinstance(params, list):
        raise _invalid("params_schema.params 必须是数组")
    seen: set[str] = set()
    clean_params: list[dict[str, Any]] = []
    for p in params:
        if not isinstance(p, dict):
            raise _invalid("params_schema.params 元素必须是对象")
        key = p.get("key")
        if not isinstance(key, str) or not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", key):
            raise _invalid("参数 key 非法: %r" % (key,))
        if key in seen:
            raise _invalid("参数 key 重复: %s" % key)
        seen.add(key)
        ptype = p.get("type", "string")
        if ptype not in PARAM_TYPES:
            raise _invalid("参数 %s 的 type 非法: %r" % (key, ptype), {"allowed": sorted(PARAM_TYPES)})
        if ptype == "enum":
            opts = p.get("options")
            if not isinstance(opts, list) or not opts:
                raise _invalid("enum 参数 %s 必须有非空 options" % key)
        if ptype == "integer":
            for bound in ("min", "max"):
                if bound in p and p[bound] is not None and not isinstance(p[bound], int):
                    raise _invalid("参数 %s 的 %s 必须是整数" % (key, bound))
        if "show_when" in p and p["show_when"] is not None and not isinstance(p["show_when"], dict):
            raise _invalid("参数 %s 的 show_when 必须是对象" % key)
        clean_params.append(p)
    out["params"] = clean_params
    groups = out.get("groups")
    if groups is not None and not isinstance(groups, list):
        raise _invalid("params_schema.groups 必须是数组")
    rp = out.get("raw_passthrough")
    if rp is not None and not isinstance(rp, dict):
        raise _invalid("raw_passthrough 必须是对象")
    rp_enabled = bool((rp or {}).get("enabled", False))
    if rp_enabled and backend_kind != "http_json":
        raise _invalid("%s 不支持 raw_passthrough（仅 http_json 可开启）" % backend_kind)
    return out


def _validate_default_params(default_params: Any, schema: dict[str, Any]) -> dict[str, Any]:
    if default_params is None:
        return {}
    if not isinstance(default_params, dict):
        raise _invalid("default_params 必须是对象")
    declared = {p["key"] for p in schema.get("params", [])}
    allowed = declared | {"n"}
    unknown = [k for k in default_params if k not in allowed and k != "raw_passthrough"]
    if unknown:
        raise _invalid("default_params 含未声明参数: %s" % ", ".join(unknown), {"allowed": sorted(allowed)})
    return copy.deepcopy(default_params)


def _validate_placeholders(backend_config: dict[str, Any], schema: dict[str, Any]) -> None:
    declared = {p["key"] for p in schema.get("params", [])} | {"n"}
    for path, text in _walk_strings(backend_config):
        # 只看模板相关字段（url/headers/body_template/workflow_template/node_map）
        for m in PLACEHOLDER_RE.finditer(text):
            inner = m.group(1).strip()
            if inner == "positive" or inner == "negative":
                continue
            if inner.startswith("param."):
                pname = inner[len("param.") :]
                if pname not in declared:
                    raise _invalid(
                        "模板占位符引用了未声明参数: {{%s}}" % inner,
                        {"path": path, "declared": sorted(declared)},
                    )
                continue
            if inner.startswith("secret:"):
                sname = inner[len("secret:") :]
                if not re.match(r"^[A-Z][A-Z0-9_]*$", sname):
                    raise _invalid("{{secret:NAME}} 名称非法: %s" % sname, {"path": path})
                continue
            raise _invalid("不支持的模板占位符: {{%s}}" % inner, {"path": path})


def _reject_literal_secrets(cfg: Any) -> None:
    for path, text in _walk_strings(cfg):
        if SUSPICIOUS_SECRET_RE.search(text):
            raise _invalid("配置中疑似含明文密钥（请改用 {{secret:NAME}}）", {"path": path})
    if isinstance(cfg, dict):
        headers = cfg.get("headers")
        if isinstance(headers, dict):
            for hk, hv in headers.items():
                if not isinstance(hv, str):
                    continue
                if str(hk).lower() in SENSITIVE_HEADERS and "{{secret:" not in hv:
                    raise _invalid(
                        "敏感请求头 %s 必须使用 {{secret:NAME}}，不允许明文" % hk,
                        {"header": hk},
                    )


def _validate_backend_config(kind: str, cfg: Any, schema: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(cfg, dict):
        raise _invalid("backend_config 必须是对象")
    out = copy.deepcopy(cfg)
    out["kind"] = kind
    if kind == "paid_imagegen":
        # provider 存在 model_configs.provider 列（由 validate_model_payload 统一解析/校验），backend_config 不重复存
        out.pop("provider", None)
        paid_bot = out.get("paid_bot") or "bot-12"
        if not isinstance(paid_bot, str) or not paid_bot.strip():
            raise _invalid("backend_config.paid_bot 非法")
        out["paid_bot"] = paid_bot.strip()
        out.setdefault("channel", "auto")
        if "imagegen_path" in out and not isinstance(out["imagegen_path"], str):
            raise _invalid("imagegen_path 必须是字符串")
        return out
    if kind == "http_json":
        url = out.get("url")
        if not isinstance(url, str) or not re.match(r"^https?://", url):
            raise _invalid("http_json 需要 http(s) url")
        method = str(out.get("method") or "POST").upper()
        if method not in ("POST", "PUT", "PATCH", "GET"):
            raise _invalid("http_json method 非法")
        out["method"] = method
        headers = out.get("headers", {})
        if not isinstance(headers, dict):
            raise _invalid("headers 必须是对象")
        for k, v in headers.items():
            if not isinstance(v, str):
                raise _invalid("headers 值必须是字符串")
        out["headers"] = headers
        if "body_template" in out and not isinstance(out["body_template"], (dict, list, str)):
            raise _invalid("body_template 类型非法")
        resp = out.get("response")
        if not isinstance(resp, dict) or not isinstance(resp.get("images_path"), str) or not resp.get("images_path"):
            raise _invalid("response.images_path 必填")
        out["response"] = resp
        try:
            out["timeout_s"] = float(out.get("timeout_s", 120))
        except Exception:
            raise _invalid("timeout_s 必须是数字")
        if "pricing" in out and not isinstance(out["pricing"], dict):
            raise _invalid("pricing 必须是对象")
        for cap_key in ("daily_cap_cny", "total_cap_cny", "single_max_cny"):
            if cap_key in out:
                val = out[cap_key]
                if val is None or val == "":
                    # 旧模型级限额统一收口：默认不设限（null/空 = 不启用）
                    out[cap_key] = None
                    continue
                if isinstance(val, bool):
                    raise _invalid("%s 必须是数字或 null" % cap_key)
                try:
                    fv = float(val)
                except Exception:
                    raise _invalid("%s 必须是数字" % cap_key)
                if not math.isfinite(fv) or fv < 0:
                    raise _invalid("%s 必须是非负有限数字" % cap_key)
                out[cap_key] = fv
        rate = out.get("rate")
        if rate is not None:
            if not isinstance(rate, dict):
                raise _invalid("rate 必须是对象")
            allowed_rate = {"max_per_minute", "min_interval_s", "max_concurrent"}
            unknown_rate = sorted(k for k in rate if k not in allowed_rate)
            if unknown_rate:
                raise _invalid("rate 含不支持字段: %s" % ", ".join(unknown_rate), {"allowed": sorted(allowed_rate)})
            if rate.get("max_per_minute") is not None:
                v = rate["max_per_minute"]
                if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 600:
                    raise _invalid("rate.max_per_minute 必须是 1–600 的整数")
            if rate.get("min_interval_s") is not None:
                v = rate["min_interval_s"]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or float(v) < 0:
                    raise _invalid("rate.min_interval_s 必须是非负数字")
            if rate.get("max_concurrent") is not None:
                v = rate["max_concurrent"]
                if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 16:
                    raise _invalid("rate.max_concurrent 必须是 1–16 的整数")
        _reject_literal_secrets(out)
        _validate_placeholders(out, schema)
        return out
    if kind == "comfyui":
        base_url = out.get("base_url")
        if not isinstance(base_url, str) or not re.match(r"^https?://", base_url):
            raise _invalid("comfyui 需要 http(s) base_url")
        for k in ("workflow_template",):
            if k in out and not isinstance(out[k], (dict, list)):
                raise _invalid("%s 必须是对象/数组" % k)
        if "node_map" in out and not isinstance(out["node_map"], dict):
            raise _invalid("node_map 必须是对象")
        _reject_literal_secrets(out)
        _validate_placeholders(out, schema)
        return out
    if kind in TEXT_BACKEND_KINDS:
        base_url = out.get("base_url")
        if not isinstance(base_url, str) or not re.match(r"^https?://", base_url):
            raise _invalid("%s 需要 http(s) base_url" % kind)
        out["base_url"] = base_url.strip()
        explicit = out.get("secret_name")
        if explicit is not None:
            if not isinstance(explicit, str) or not SECRET_NAME_RE.match(explicit):
                raise _invalid("backend_config.secret_name 非法（大写字母/数字/下划线）")
        if "model" in out and out["model"] is not None and not isinstance(out["model"], str):
            raise _invalid("backend_config.model 必须是字符串")
        if "max_tokens" in out and out["max_tokens"] is not None:
            v = out["max_tokens"]
            if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 200000:
                raise _invalid("backend_config.max_tokens 必须是 1–200000 的整数")
        if "timeout_s" in out and out["timeout_s"] is not None:
            v = out["timeout_s"]
            if isinstance(v, bool):
                raise _invalid("backend_config.timeout_s 必须是正数")
            try:
                fv = float(v)
            except Exception:
                raise _invalid("backend_config.timeout_s 必须是正数")
            if not math.isfinite(fv) or fv <= 0 or fv > 3600:
                raise _invalid("backend_config.timeout_s 必须是 0–3600 的正数")
            out["timeout_s"] = fv
        if "temperature" in out and out["temperature"] is not None:
            v = out["temperature"]
            if isinstance(v, bool):
                raise _invalid("backend_config.temperature 必须是 0–2 的数字")
            try:
                fv = float(v)
            except Exception:
                raise _invalid("backend_config.temperature 必须是 0–2 的数字")
            if not math.isfinite(fv) or fv < 0 or fv > 2:
                raise _invalid("backend_config.temperature 必须在 0–2")
            out["temperature"] = fv
        for ck in ("cost_cny_per_1k_in", "cost_cny_per_1k_out"):
            if ck in out and out[ck] is not None:
                v = out[ck]
                if isinstance(v, bool):
                    raise _invalid("backend_config.%s 必须是非负数字" % ck)
                try:
                    fv = float(v)
                except Exception:
                    raise _invalid("backend_config.%s 必须是非负数字" % ck)
                if not math.isfinite(fv) or fv < 0:
                    raise _invalid("backend_config.%s 必须是非负数字" % ck)
                out[ck] = fv
        if "context_turns" in out and out["context_turns"] is not None:
            v = out["context_turns"]
            if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 100:
                raise _invalid("backend_config.context_turns 必须是 1–100 的整数")
        _reject_literal_secrets(out)
        return out
    raise _invalid("backend_kind 非法", {"allowed": list(BACKEND_KINDS)})


def validate_model_payload(
    payload: dict[str, Any],
    *,
    key: str | None = None,
    partial_existing: dict | None = None,
    existing_provider: str | None = None,
) -> dict[str, Any]:
    data = dict(payload or {})
    model_key = key if key is not None else data.get("key")
    if not isinstance(model_key, str) or not KEY_RE.match(model_key):
        raise _invalid("模型 key 非法（小写字母/数字/_-）", {"key": model_key})
    display_name = data.get("display_name")
    if not isinstance(display_name, str) or not display_name.strip():
        raise _invalid("display_name 必填")
    display_name = display_name.strip()
    if len(display_name) > 120:
        raise _invalid("display_name 最长 120 字")
    kind = data.get("backend_kind")
    if kind not in BACKEND_KINDS:
        raise _invalid("backend_kind 非法", {"allowed": list(BACKEND_KINDS)})
    caps = _validate_capabilities(data.get("capabilities", {}), kind)
    raw_backend = data.get("backend_config") if isinstance(data.get("backend_config"), dict) else {}
    raw_backend_provider = raw_backend.get("provider")
    schema = _validate_schema(data.get("params_schema", {"params": []}), kind)
    defaults = _validate_default_params(data.get("default_params", {}), schema)
    backend = _validate_backend_config(kind, data.get("backend_config", {}), schema)
    enabled = bool(data.get("enabled", True))
    is_default = bool(data.get("is_default", False))
    model_name = data.get("model_name")
    if model_name is not None and not isinstance(model_name, str):
        raise _invalid("model_name 必须是字符串")
    if isinstance(model_name, str):
        model_name = model_name.strip() or None
    if kind in TEXT_BACKEND_KINDS and not model_name:
        bm = backend.get("model")
        if isinstance(bm, str) and bm.strip():
            model_name = bm.strip()
        else:
            raise _invalid("%s 需要模型名（model_name 或 backend_config.model）" % kind)
    provider = data.get("provider")
    if kind == "paid_imagegen":
        candidates = [c for c in (provider, raw_backend_provider) if c not in (None, "")]
        if existing_provider is not None and existing_provider != "auto":
            # 只读说明行（如 seedream-readonly）保持原 provider，不允许被改写为可执行 auto
            if any(c != existing_provider for c in candidates):
                raise _invalid("只读说明模型不可更改 provider", {"provider": existing_provider})
            provider = existing_provider
        else:
            if any(c != "auto" for c in candidates):
                raise _invalid("paid_imagegen 当前仅支持 provider=auto（wrapper 无公开 --provider）", {"provider": candidates})
            provider = "auto"
    raw_source = data.get("secret_source")
    if raw_source is None or (isinstance(raw_source, str) and not raw_source.strip()):
        secret_source = "external" if kind == "paid_imagegen" else "file"
    elif isinstance(raw_source, str) and raw_source in SECRET_SOURCES:
        secret_source = raw_source
    else:
        raise _invalid("secret_source 非法（可选 file/keychain/external）", {"allowed": list(SECRET_SOURCES)})
    if kind == "paid_imagegen":
        if secret_source != "external":
            raise _invalid("paid_imagegen 模型密钥由外部脚本管理（secret_source 必须为 external）")
    elif secret_source == "external":
        raise _invalid("仅 paid_imagegen 模型可使用 secret_source=external")
    top_secret_name = data.get("secret_name")
    if top_secret_name is not None:
        if not isinstance(top_secret_name, str) or not SECRET_NAME_RE.match(top_secret_name):
            raise _invalid("secret_name 非法（大写字母/数字/下划线）")
        if kind == "paid_imagegen":
            raise _invalid("paid_imagegen 模型不使用工作台密钥引用名")
        backend = dict(backend)
        backend["secret_name"] = top_secret_name
    _names, primary_secret = model_secret_names(kind, model_key, backend)
    if secret_source == "external":
        primary_secret = None
    return {
        "key": model_key,
        "display_name": display_name,
        "backend_kind": kind,
        "enabled": enabled,
        "is_default": is_default,
        "provider": provider,
        "model_name": model_name,
        "capabilities": caps,
        "params_schema": schema,
        "default_params": defaults,
        "backend_config": backend,
        "secret_name": primary_secret,
        "secret_source": secret_source,
    }


def _row_values(v: dict[str, Any], ts: str) -> tuple:
    return (
        v["display_name"],
        v["backend_kind"],
        1 if v["enabled"] else 0,
        1 if v["is_default"] else 0,
        v["provider"],
        v["model_name"],
        json.dumps(v["capabilities"], ensure_ascii=False),
        json.dumps(v["params_schema"], ensure_ascii=False),
        json.dumps(v["default_params"], ensure_ascii=False),
        json.dumps(v["backend_config"], ensure_ascii=False),
        v.get("secret_name"),
        v.get("secret_source") or "file",
        ts,
    )


def create_model(conn: sqlite3.Connection, payload: dict[str, Any], *, secrets: Any = None) -> dict[str, Any]:
    v = validate_model_payload(payload)
    _ensure_secret_source_available(secrets, v["secret_source"], v["key"])
    ts = now_iso()
    exists = conn.execute("SELECT 1 FROM model_configs WHERE key=?", (v["key"],)).fetchone()
    if exists:
        raise conflict("model_key_exists", "模型 key 已存在", {"key": v["key"]})
    with tx(conn):
        if v["is_default"]:
            conn.execute("UPDATE model_configs SET is_default=0 WHERE is_default=1")
        conn.execute(
            """INSERT INTO model_configs
               (key, display_name, backend_kind, enabled, is_default, provider, model_name,
                capabilities_json, params_schema_json, default_params_json, backend_config_json,
                secret_name, secret_source, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (v["key"],) + _row_values(v, ts)[:12] + (ts, ts),
        )
        audit_event(
            conn,
            "model",
            v["key"],
            "model.create",
            {
                "model_key": v["key"],
                "backend_kind": v["backend_kind"],
                "secret_names": model_secret_names(v["backend_kind"], v["key"], v["backend_config"])[0],
            },
        )
    return get_model(conn, v["key"], secrets=secrets)


def update_model(conn: sqlite3.Connection, key: str, payload: dict[str, Any], *, secrets: Any = None) -> dict[str, Any]:
    row = get_model_row(conn, key)
    existing = parse_model_row_raw(row)
    new_kind = (payload or {}).get("backend_kind")
    if new_kind is not None and new_kind != existing["backend_kind"]:
        active = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM generations WHERE model_config_id=? AND status IN ('queued','running')",
                (int(row["id"]),),
            ).fetchone()["c"]
        )
        if active:
            raise conflict(
                "model_in_use",
                "有排队/运行中的批次引用该模型，不能修改 backend_kind",
                {"model_key": key, "active_generations": active},
            )
    merged_payload = dict(existing)
    merged_payload.update(payload or {})
    merged_payload["key"] = key
    if "secret_name" not in (payload or {}):
        merged_payload.pop("secret_name", None)
    kind_changed = new_kind is not None and new_kind != existing["backend_kind"]
    if kind_changed and "secret_source" not in (payload or {}):
        merged_payload.pop("secret_source", None)
    # PATCH 语义：只覆盖传入字段
    for field in ("display_name", "backend_kind", "capabilities", "params_schema", "default_params", "backend_config"):
        if field not in (payload or {}):
            if field == "capabilities":
                merged_payload[field] = existing["capabilities"]
            elif field == "params_schema":
                merged_payload[field] = existing["params_schema"]
            elif field == "default_params":
                merged_payload[field] = existing["default_params"]
            elif field == "backend_config":
                merged_payload[field] = existing["backend_config"]
            elif field == "backend_kind":
                merged_payload[field] = existing["backend_kind"]
            elif field == "display_name":
                merged_payload[field] = existing["display_name"]
    v = validate_model_payload(merged_payload, key=key, existing_provider=existing.get("provider"))
    _ensure_secret_source_available(secrets, v["secret_source"], key)
    ts = now_iso()
    with tx(conn):
        if v["is_default"]:
            conn.execute("UPDATE model_configs SET is_default=0 WHERE is_default=1 AND key<>?", (key,))
        vals = _row_values(v, ts)
        conn.execute(
            """UPDATE model_configs SET display_name=?, backend_kind=?, enabled=?, is_default=?, provider=?,
               model_name=?, capabilities_json=?, params_schema_json=?, default_params_json=?,
               backend_config_json=?, secret_name=?, secret_source=?, updated_at=? WHERE key=?""",
            vals + (key,),
        )
        audit_event(
            conn,
            "model",
            key,
            "model.update",
            {"model_key": key, "fields": sorted(k for k in (payload or {}).keys())},
        )
    return get_model(conn, key, secrets=secrets)


def set_default_model(conn: sqlite3.Connection, key: str, *, secrets: Any = None) -> dict[str, Any]:
    row = get_model_row(conn, key)
    if not row["enabled"]:
        raise conflict("model_disabled", "已停用的模型不能设为默认")
    with tx(conn):
        conn.execute("UPDATE model_configs SET is_default=0 WHERE is_default=1")
        conn.execute("UPDATE model_configs SET is_default=1, updated_at=? WHERE key=?", (now_iso(), key))
        audit_event(conn, "model", key, "model.set_default", {"model_key": key})
    return get_model(conn, key, secrets=secrets)


def set_model_enabled(conn: sqlite3.Connection, key: str, enabled: bool, *, secrets: Any = None) -> dict[str, Any]:
    get_model_row(conn, key)
    with tx(conn):
        conn.execute(
            "UPDATE model_configs SET enabled=?, updated_at=? WHERE key=?",
            (1 if enabled else 0, now_iso(), key),
        )
        audit_event(conn, "model", key, "model.disable" if not enabled else "model.enable", {"model_key": key, "enabled": bool(enabled)})
    return get_model(conn, key, secrets=secrets)


def set_model_secret(
    conn: sqlite3.Connection,
    settings,
    key: str,
    value: Any,
    *,
    secret_name: str | None = None,
) -> dict[str, Any]:
    raw = get_model(conn, key, raw=True)
    names, primary = model_secret_names_from(raw)
    source = _secret_source_of(raw)
    if not names or source == "external":
        raise unprocessable(
            "secret_not_supported",
            "该模型类型不使用工作台密钥（可选付费后端的凭据由外部脚本管理）",
            {"model_key": key, "backend_kind": raw.get("backend_kind")},
        )
    target = secret_name or primary
    if not isinstance(target, str) or target not in names:
        raise unprocessable(
            "secret_name_invalid",
            "该模型未声明密钥名：%s" % target,
            {"model_key": key, "allowed_secret_names": names},
        )
    try:
        st = secret_set(settings.secrets, target, value, source)
    except SecretValidationError as e:
        raise unprocessable("secret_invalid", str(e), {"model_key": key, "secret_name": target})
    except SecretStoreUnavailableError as e:
        raise conflict(
            "secret_keychain_unavailable",
            str(e),
            {"model_key": key, "secret_name": target, "secret_source": source},
        )
    except SecretStoreError as e:
        raise conflict("secret_store_untrusted", str(e), {"model_key": key, "secret_name": target})
    with tx(conn):
        audit_event(
            conn,
            "model_secret",
            key,
            "model.secret_set",
            {"model_key": key, "secret_name": target},
        )
    return {
        "model_key": key,
        "secret_name": target,
        "configured": True,
        "masked_tail": st.masked_tail,
        "updated_at": st.updated_at,
    }


def delete_model_secret(conn: sqlite3.Connection, settings, key: str, *, secret_name: str | None = None) -> dict[str, Any]:
    raw = get_model(conn, key, raw=True)
    names, primary = model_secret_names_from(raw)
    source = _secret_source_of(raw)
    if not names or source == "external":
        raise unprocessable(
            "secret_not_supported",
            "该模型类型不使用工作台密钥（可选付费后端的凭据由外部脚本管理）",
            {"model_key": key, "backend_kind": raw.get("backend_kind")},
        )
    target = secret_name or primary
    if not isinstance(target, str) or target not in names:
        raise unprocessable(
            "secret_name_invalid",
            "该模型未声明密钥名：%s" % target,
            {"model_key": key, "allowed_secret_names": names},
        )
    try:
        secret_delete(settings.secrets, target, source)
        st = secret_status(settings.secrets, target, source)
    except SecretStoreUnavailableError as e:
        raise conflict(
            "secret_keychain_unavailable",
            str(e),
            {"model_key": key, "secret_name": target, "secret_source": source},
        )
    except SecretStoreError as e:
        raise conflict("secret_store_untrusted", str(e), {"model_key": key, "secret_name": target})
    with tx(conn):
        audit_event(
            conn,
            "model_secret",
            key,
            "model.secret_delete",
            {"model_key": key, "secret_name": target},
        )
    return {
        "model_key": key,
        "secret_name": target,
        "configured": bool(st.configured),
        "masked_tail": st.masked_tail if st.configured else None,
    }


def test_model(conn: sqlite3.Connection, paid, key: str, *, settings=None) -> dict[str, Any]:
    raw = get_model(conn, key, raw=True)
    kind = raw["backend_kind"]
    backend = raw["backend_config"] or {}
    if kind == "paid_imagegen":
        res = paid.probe(str(backend.get("paid_bot") or "bot-12"))
    elif kind in TEXT_BACKEND_KINDS:
        names, primary = model_secret_names_from(raw)
        source = _secret_source_of(raw)
        secret_ok = False
        if settings and primary:
            st = _secret_status_or_conflict(settings.secrets, primary, source, key)
            secret_ok = bool(st.configured)
        if not names or not secret_ok:
            res = {"ok": False, "detail": "未配置密钥 %s" % (primary or (names[0] if names else "")), "exit_code": None}
        else:
            base_url = str(backend.get("base_url") or "").strip()
            if not base_url:
                res = {"ok": False, "detail": "未配置 URL", "exit_code": None}
            else:
                import httpx

                try:
                    tok = secret_get(settings.secrets, primary, source) or ""
                    headers = {"Authorization": "Bearer " + tok} if tok else {}
                    with httpx.Client(timeout=10.0, follow_redirects=False) as hc:
                        resp = hc.get(base_url, headers=headers)
                    res = {
                        "ok": 200 <= resp.status_code < 400,
                        "detail": {"http_status": resp.status_code},
                        "exit_code": None,
                    }
                except Exception as e:  # noqa: BLE001
                    res = {"ok": False, "detail": "连接失败：%s" % type(e).__name__, "exit_code": None}
    else:
        base_url = str(backend.get("url") or backend.get("base_url") or "")
        if kind == "comfyui":
            target = base_url.rstrip("/") + "/object_info"
        else:
            target = base_url
        if not target:
            res = {"ok": False, "detail": "未配置 URL", "exit_code": None}
        else:
            import httpx

            try:
                with httpx.Client(timeout=10.0, follow_redirects=False) as hc:
                    resp = hc.get(target)
                res = {"ok": 200 <= resp.status_code < 400, "detail": {"http_status": resp.status_code}, "exit_code": None}
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "detail": "连接失败：%s" % type(e).__name__, "exit_code": None}
    ts = now_iso()
    stored = {
        "ok": bool(res.get("ok")),
        "detail": res.get("detail"),
        "exit_code": res.get("exit_code"),
    }
    detail_text = json.dumps(stored, ensure_ascii=False, default=str)
    if len(detail_text) > 1000:
        stored["detail"] = str(stored.get("detail"))[:500]
    with tx(conn):
        conn.execute(
            "UPDATE model_configs SET last_test_at=?, last_test_json=? WHERE key=?",
            (ts, json.dumps(stored, ensure_ascii=False, default=str), key),
        )
        audit_event(conn, "model", key, "model.test", {"model_key": key, "ok": bool(res.get("ok")), "exit_code": res.get("exit_code")})
    out = dict(res)
    out["tested_at"] = ts
    return out


# ---------------------------------------------------------------- 能力指派与解析
def list_capabilities(conn: sqlite3.Connection, *, secrets: Any = None) -> list[dict[str, Any]]:
    models = list_models(conn, secrets=secrets)
    by_key = {m["key"]: m for m in models}
    assignments = {
        str(r["capability"]): str(r["model_key"])
        for r in conn.execute("SELECT capability, model_key FROM capability_models").fetchall()
    }
    rows: list[dict[str, Any]] = []
    for cap in CAPABILITIES:
        label = CAPABILITY_LABELS[cap]
        declared = [m for m in models if has_capability(m, cap)]
        eligible = [m for m in declared if m["enabled"]]
        assigned_key = assignments.get(cap)
        assigned = by_key.get(assigned_key) if assigned_key else None
        effective: dict[str, Any] | None = None
        status = "unassigned"
        warning: str | None = None
        if assigned_key:
            if assigned is None:
                status = "missing"
                warning = "已选的模型（%s）已不存在，请重新选择。" % assigned_key
            elif not assigned["enabled"]:
                status = "disabled"
                warning = "已选的『%s』已停用，请重新选择。" % model_display(assigned)
            elif not has_capability(assigned, cap):
                status = "incompatible"
                warning = "已选的『%s』不再支持「%s」能力，请重新选择。" % (model_display(assigned), label)
            else:
                effective = assigned
                status = "assigned"
        else:
            default_model = next((m for m in models if m["is_default"]), None)
            if default_model is not None and default_model["enabled"] and has_capability(default_model, cap):
                effective = default_model
                status = "default"
            elif default_model is not None and has_capability(default_model, cap) and not default_model["enabled"]:
                status = "disabled"
                warning = "已选的『%s』已停用，请重新选择。" % model_display(default_model)
        if effective is None and not warning:
            warning = "还没有可用的『%s』模型，请先到 系统配置 → 能力指派 选择模型。" % label
        secret_warning = None
        if effective is not None and effective.get("secret_name") and not effective.get("secret_configured"):
            secret_warning = "『%s』还没填密钥，点这里去填写 →" % model_display(effective)
        rows.append(
            {
                "capability": cap,
                "key": cap,
                "label": label,
                "description": CAPABILITY_DESCRIPTIONS[cap],
                "selected_model_key": assigned_key,
                "effective_model_key": effective["key"] if effective else None,
                "status": status,
                "warning": warning,
                "secret_warning": secret_warning,
                "effective_model": (
                    {
                        "key": effective["key"],
                        "display_name": effective["display_name"],
                        "secret_name": effective.get("secret_name"),
                        "secret_source": effective.get("secret_source"),
                        "secret_configured": effective.get("secret_configured"),
                        "masked_tail": effective.get("masked_tail"),
                    }
                    if effective
                    else None
                ),
                "options": [
                    {
                        "key": m["key"],
                        "display_name": m["display_name"],
                        "is_default": m["is_default"],
                        "secret_name": m.get("secret_name"),
                        "secret_source": m.get("secret_source"),
                        "secret_configured": m.get("secret_configured"),
                        "masked_tail": m.get("masked_tail"),
                    }
                    for m in eligible
                ],
                "declared_models": [
                    {"key": m["key"], "display_name": m["display_name"], "enabled": m["enabled"]}
                    for m in declared
                ],
            }
        )
    return rows


def set_capability_model(
    conn: sqlite3.Connection,
    capability: str,
    model_key: str | None,
    *,
    secrets: Any = None,
) -> dict[str, Any]:
    if capability not in CAPABILITIES:
        raise unprocessable("capability_invalid", "能力非法", {"allowed": list(CAPABILITIES)})
    if model_key is not None and not isinstance(model_key, str):
        raise unprocessable("validation_error", "model_key 必须是字符串或 null")
    ts = now_iso()
    if not model_key:
        with tx(conn):
            conn.execute("DELETE FROM capability_models WHERE capability=?", (capability,))
            audit_event(conn, "capability", capability, "capability.clear", {"capability": capability})
    else:
        row = get_model_row(conn, model_key)
        model = parse_model_row_raw(row)
        if not model["enabled"]:
            raise conflict(
                "model_disabled",
                "已停用的模型不能指派能力：%s" % model_display(model),
                {"model_key": model_key, "capability": capability},
            )
        if not has_capability(model, capability):
            raise unprocessable(
                "capability_mismatch",
                "模型『%s』不具备「%s」能力" % (model_display(model), CAPABILITY_LABELS[capability]),
                {"model_key": model_key, "capability": capability},
            )
        with tx(conn):
            conn.execute(
                """INSERT INTO capability_models(capability, model_key, updated_at) VALUES (?,?,?)
                   ON CONFLICT(capability) DO UPDATE SET model_key=excluded.model_key, updated_at=excluded.updated_at""",
                (capability, model_key, ts),
            )
            audit_event(
                conn,
                "capability",
                capability,
                "capability.assign",
                {"capability": capability, "model_key": model_key},
            )
    rows = list_capabilities(conn, secrets=secrets)
    return next(r for r in rows if r["capability"] == capability)


def resolve_capability_model(
    conn: sqlite3.Connection,
    capability: str,
    *,
    explicit_key: str | None = None,
    secrets: Any = None,
    require_secret: bool = True,
) -> dict[str, Any]:
    """按「显式指定 → 能力指派 → 默认模型（须具备能力）」解析执行模型；返回 raw 模型 dict。"""
    if capability not in CAPABILITIES:
        raise unprocessable("capability_invalid", "能力非法", {"allowed": list(CAPABILITIES)})
    label = CAPABILITY_LABELS[capability]
    model: dict[str, Any] | None = None
    if explicit_key:
        row = conn.execute("SELECT * FROM model_configs WHERE key=?", (explicit_key,)).fetchone()
        if not row:
            raise not_found("模型配置不存在", "model_not_found")
        m = parse_model_row_raw(row)
        if not m["enabled"]:
            raise conflict("model_disabled", "模型已停用：%s" % model_display(m), {"model_key": explicit_key, "capability": capability})
        if not has_capability(m, capability):
            raise unprocessable(
                "capability_mismatch",
                "模型『%s』不具备「%s」能力" % (model_display(m), label),
                {"model_key": explicit_key, "capability": capability},
            )
        model = m
    else:
        arow = conn.execute("SELECT model_key FROM capability_models WHERE capability=?", (capability,)).fetchone()
        if arow:
            mkey = str(arow["model_key"])
            mrow = conn.execute("SELECT * FROM model_configs WHERE key=?", (mkey,)).fetchone()
            if not mrow:
                raise conflict(
                    "model_unavailable",
                    "已选的模型（%s）已不存在，请先到 系统配置 → 能力指派 重新选择模型。" % mkey,
                    {"capability": capability, "model_key": mkey},
                )
            m = parse_model_row_raw(mrow)
            if not m["enabled"]:
                raise conflict(
                    "model_unavailable",
                    "已选的『%s』已停用，请先到 系统配置 → 能力指派 重新选择模型。" % model_display(m),
                    {"capability": capability, "model_key": mkey},
                )
            if not has_capability(m, capability):
                raise conflict(
                    "model_unavailable",
                    "已选的『%s』不再支持「%s」能力，请重新选择。" % (model_display(m), label),
                    {"capability": capability, "model_key": mkey},
                )
            model = m
        else:
            drow = conn.execute("SELECT * FROM model_configs WHERE is_default=1 LIMIT 1").fetchone()
            if drow:
                dm = parse_model_row_raw(drow)
                if has_capability(dm, capability):
                    if not dm["enabled"]:
                        raise conflict(
                            "model_unavailable",
                            "默认模型『%s』已停用，请先到 系统配置 → 能力指派 选择模型。" % model_display(dm),
                            {"capability": capability, "model_key": dm["key"]},
                        )
                    model = dm
        if model is None:
            raise conflict(
                "model_unavailable",
                "还没有可用的『%s』模型，请先到 系统配置 → 能力指派 选择模型。" % label,
                {"capability": capability},
            )
    if require_secret:
        try:
            missing = required_missing_secrets(model, secrets)
        except SecretStoreUnavailableError as e:
            raise conflict(
                "secret_keychain_unavailable",
                str(e),
                {"model_key": model["key"], "capability": capability, "secret_source": _secret_source_of(model)},
            )
        except SecretStoreError as e:
            raise conflict(
                "secret_store_untrusted",
                str(e),
                {"model_key": model["key"], "capability": capability},
            )
        if missing:
            raise conflict(
                "model_secret_missing",
                "模型『%s』还没配置密钥 %s，请先到 系统配置 → 模型管理 填写密钥。" % (model_display(model), "、".join(missing)),
                {"model_key": model["key"], "secret_names": missing, "secret_name": missing[0]},
            )
    return model


# ---------------------------------------------------------------- 参数合并 / 校验
def _capability_ok(param: dict[str, Any], capabilities: dict[str, Any]) -> bool:
    sw = param.get("show_when")
    if isinstance(sw, dict) and sw.get("capability"):
        return bool(capabilities.get(sw["capability"]))
    return True


def effective_params(model: dict[str, Any]) -> list[dict[str, Any]]:
    caps = model.get("capabilities") or {}
    params = (model.get("params_schema") or {}).get("params") or []
    return [p for p in params if _capability_ok(p, caps)]


def raw_passthrough_enabled(model: dict[str, Any]) -> bool:
    # comfyui 为占位后端，暂不支持原始 JSON 透传；仅 http_json 可开启
    if model.get("backend_kind") != "http_json":
        return False
    rp = (model.get("params_schema") or {}).get("raw_passthrough") or {}
    return bool(rp.get("enabled"))


def _check_value(spec: dict[str, Any], value: Any) -> Any:
    key = spec["key"]
    ptype = spec.get("type", "string")
    nullable = bool(spec.get("nullable", False))
    if value is None:
        if nullable or ptype == "refs":
            return None
        if ptype == "string" or ptype in ("text", "textarea", "size"):
            return ""
        raise unprocessable("model_param_invalid", "参数 %s 不能为 null" % key)
    if ptype == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            else:
                raise unprocessable("model_param_invalid", "参数 %s 必须是整数" % key, {"key": key})
        if spec.get("min") is not None and value < int(spec["min"]):
            raise unprocessable("model_param_invalid", "参数 %s 小于最小值 %s" % (key, spec["min"]), {"key": key, "min": spec["min"]})
        if spec.get("max") is not None and value > int(spec["max"]):
            raise unprocessable("model_param_invalid", "参数 %s 大于最大值 %s" % (key, spec["max"]), {"key": key, "max": spec["max"]})
        return value
    if ptype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise unprocessable("model_param_invalid", "参数 %s 必须是数字" % key, {"key": key})
        return value
    if ptype == "boolean":
        if not isinstance(value, bool):
            raise unprocessable("model_param_invalid", "参数 %s 必须是布尔值" % key, {"key": key})
        return value
    if ptype == "enum":
        opts = spec.get("options") or []
        if value not in opts:
            raise unprocessable("model_param_invalid", "参数 %s 不在允许值内" % key, {"key": key, "allowed": opts})
        return value
    if ptype in ("string", "text", "textarea", "size"):
        if not isinstance(value, str):
            raise unprocessable("model_param_invalid", "参数 %s 必须是字符串" % key, {"key": key})
        if ptype == "size" and not value.strip():
            raise unprocessable("model_param_invalid", "参数 %s 不能为空" % key, {"key": key})
        return value
    if ptype == "json":
        return value
    if ptype == "refs":
        if not isinstance(value, list):
            raise unprocessable("model_param_invalid", "参数 %s 必须是数组" % key, {"key": key})
        return value
    return value


def merge_and_validate_params(
    model: dict[str, Any],
    user_params: dict[str, Any] | None,
    *,
    n: int | None = None,
    raw_passthrough: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int]:
    """合并默认值 + 校验参数；返回 (final_params, n)。未知参数 → 422 model_param_unknown。"""
    caps = model.get("capabilities") or {}
    schema = model.get("params_schema") or {}
    eff = effective_params(model)
    eff_by_key = {p["key"]: p for p in eff}
    all_declared = {p["key"] for p in (schema.get("params") or [])}
    user_params = dict(user_params or {})
    if not isinstance(user_params, dict):
        raise unprocessable("validation_error", "params 必须是对象")

    rp_inline = user_params.pop("raw_passthrough", None)
    if raw_passthrough is None:
        raw_passthrough = rp_inline

    allowed = set(eff_by_key.keys()) | {"n"}
    unknown = sorted(k for k in user_params.keys() if k not in allowed)
    if unknown:
        hidden = [k for k in unknown if k in all_declared]
        raise unprocessable(
            "model_param_unknown",
            "模型不支持这些参数：%s" % ", ".join(unknown),
            {"unknown": unknown, "allowed": sorted(allowed), "unsupported_by_capability": hidden},
        )

    # 1) schema 默认
    merged: dict[str, Any] = {}
    for p in eff:
        if "default" in p:
            merged[p["key"]] = p["default"]
    # 2) 模型默认（覆盖 schema 默认）
    for k, v in (model.get("default_params") or {}).items():
        if k in eff_by_key or k == "n":
            merged[k] = v
    # 3) 用户值
    for k, v in user_params.items():
        merged[k] = v

    # 校验已声明参数
    for key, spec in eff_by_key.items():
        if key in merged:
            merged[key] = _check_value(spec, merged[key])

    # n：body n > params n > default
    n_raw = n if n is not None else merged.get("n", 1)
    if isinstance(n_raw, bool) or not isinstance(n_raw, int):
        if isinstance(n_raw, float) and n_raw.is_integer():
            n_raw = int(n_raw)
        else:
            raise unprocessable("validation_error", "n 必须是整数")
    max_cap = min(int(caps.get("max_n", 1) or 1), 10)
    if n_raw < 1 or n_raw > max_cap:
        raise unprocessable("validation_error", "n 必须在 1–%d" % max_cap, {"n": n_raw, "max": max_cap})
    merged["n"] = n_raw

    # raw passthrough 校验
    if raw_passthrough is not None:
        if not raw_passthrough_enabled(model):
            raise unprocessable(
                "raw_passthrough_not_allowed",
                "该模型未开启原始 JSON 透传（仅 http_json/comfyui 可开启）",
                {"model_key": model.get("key")},
            )
        if not isinstance(raw_passthrough, dict):
            raise unprocessable("raw_passthrough_invalid", "raw_passthrough 必须是 JSON 对象")
        bad = sorted(k for k in raw_passthrough.keys() if k in RAW_PASSTHROUGH_RESERVED)
        if bad:
            raise unprocessable(
                "raw_passthrough_invalid",
                "raw_passthrough 不能覆盖保留字段：%s" % ", ".join(bad),
                {"reserved": bad},
            )
        merged["raw_passthrough"] = dict(raw_passthrough)
    return merged, n_raw


def http_json_unit_cost(model: dict[str, Any], params: dict[str, Any]) -> float:
    backend = model.get("backend_config") or {}
    pricing = backend.get("pricing") or {}
    size = str(params.get("size")) if params.get("size") is not None else None
    unit = None
    by_size = pricing.get("by_size")
    if isinstance(by_size, dict) and size and size in by_size:
        try:
            unit = float(by_size[size])
        except Exception:
            unit = None
    if unit is None:
        try:
            unit = float(pricing.get("unit_cny", 0.0))
        except Exception:
            unit = 0.0
    return round(unit, 4)
