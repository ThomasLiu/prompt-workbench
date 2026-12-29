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
from ..util import now_iso
from .audit import audit_event

BACKEND_KINDS = ("paid_imagegen", "http_json", "comfyui")
MODES = ("t2i", "edit")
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


def parse_model_row(row: sqlite3.Row | dict, *, admin: bool = False) -> dict[str, Any]:
    d = dict(row)
    caps = _json_load(d.get("capabilities_json"), {})
    schema = _json_load(d.get("params_schema_json"), {})
    default_params = _json_load(d.get("default_params_json"), {})
    backend_config = _json_load(d.get("backend_config_json"), {})
    clean_backend, secret_names = sanitize_backend_config(backend_config)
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
        "params_schema": schema if isinstance(schema, dict) else {},
        "default_params": default_params if isinstance(default_params, dict) else {},
        "backend_config": clean_backend if isinstance(clean_backend, dict) else {},
        "secret_names": secret_names,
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


def get_model(conn: sqlite3.Connection, key: str, *, raw: bool = False) -> dict[str, Any]:
    row = get_model_row(conn, key)
    return parse_model_row_raw(row) if raw else parse_model_row(row)


def list_models(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM model_configs ORDER BY is_default DESC, id ASC").fetchall()
    return [parse_model_row(r) for r in rows]


def get_default_model(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM model_configs WHERE is_default=1 LIMIT 1").fetchone()
    return parse_model_row(row) if row else None


# ---------------------------------------------------------------- 校验
def _invalid(message: str, details: dict | None = None) -> ApiError:
    return unprocessable("model_config_invalid", message, details or {})


def _validate_capabilities(caps: Any) -> dict[str, Any]:
    if not isinstance(caps, dict):
        raise _invalid("capabilities 必须是对象")
    modes = caps.get("modes", ["t2i"])
    if not isinstance(modes, list) or not modes or any(m not in MODES for m in modes):
        raise _invalid("capabilities.modes 非法（可选 t2i/edit）")
    out = dict(caps)
    out["modes"] = list(dict.fromkeys(modes))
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
                if val is None or isinstance(val, bool):
                    raise _invalid("%s 不能为 null，必须是数字" % cap_key)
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
    caps = _validate_capabilities(data.get("capabilities", {}))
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
        ts,
    )


def create_model(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    v = validate_model_payload(payload)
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
                created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (v["key"],) + _row_values(v, ts)[:10] + (ts, ts),
        )
        audit_event(
            conn,
            "model",
            v["key"],
            "model.create",
            {"model_key": v["key"], "secret_names": secret_names_in_config(v["backend_config"])},
        )
    return get_model(conn, v["key"])


def update_model(conn: sqlite3.Connection, key: str, payload: dict[str, Any]) -> dict[str, Any]:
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
    ts = now_iso()
    with tx(conn):
        if v["is_default"]:
            conn.execute("UPDATE model_configs SET is_default=0 WHERE is_default=1 AND key<>?", (key,))
        vals = _row_values(v, ts)
        conn.execute(
            """UPDATE model_configs SET display_name=?, backend_kind=?, enabled=?, is_default=?, provider=?,
               model_name=?, capabilities_json=?, params_schema_json=?, default_params_json=?,
               backend_config_json=?, updated_at=? WHERE key=?""",
            vals + (key,),
        )
        audit_event(
            conn,
            "model",
            key,
            "model.update",
            {"model_key": key, "fields": sorted(k for k in (payload or {}).keys())},
        )
    return get_model(conn, key)


def set_default_model(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    row = get_model_row(conn, key)
    if not row["enabled"]:
        raise conflict("model_disabled", "已停用的模型不能设为默认")
    with tx(conn):
        conn.execute("UPDATE model_configs SET is_default=0 WHERE is_default=1")
        conn.execute("UPDATE model_configs SET is_default=1, updated_at=? WHERE key=?", (now_iso(), key))
        audit_event(conn, "model", key, "model.set_default", {"model_key": key})
    return get_model(conn, key)


def set_model_enabled(conn: sqlite3.Connection, key: str, enabled: bool) -> dict[str, Any]:
    get_model_row(conn, key)
    with tx(conn):
        conn.execute(
            "UPDATE model_configs SET enabled=?, updated_at=? WHERE key=?",
            (1 if enabled else 0, now_iso(), key),
        )
        audit_event(conn, "model", key, "model.disable" if not enabled else "model.enable", {"model_key": key, "enabled": bool(enabled)})
    return get_model(conn, key)


def test_model(conn: sqlite3.Connection, paid, key: str) -> dict[str, Any]:
    raw = get_model(conn, key, raw=True)
    kind = raw["backend_kind"]
    if kind == "paid_imagegen":
        backend = raw["backend_config"] or {}
        res = paid.probe(str(backend.get("paid_bot") or "bot-12"))
        return res
    base_url = str((raw["backend_config"] or {}).get("url") or (raw["backend_config"] or {}).get("base_url") or "")
    target = base_url
    if kind == "comfyui":
        target = base_url.rstrip("/") + "/object_info"
    elif kind == "http_json":
        target = base_url
    if not target:
        return {"ok": False, "detail": "未配置 URL", "exit_code": None}
    import httpx

    try:
        with httpx.Client(timeout=10.0, follow_redirects=False) as hc:
            resp = hc.get(target)
        return {"ok": 200 <= resp.status_code < 400, "detail": {"http_status": resp.status_code}, "exit_code": None}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": "连接失败：%s" % type(e).__name__, "exit_code": None}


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
