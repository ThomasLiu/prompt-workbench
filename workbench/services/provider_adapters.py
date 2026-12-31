"""服务商适配器（item 472 §7）：3 模板常量、内置目录、¥0 探针、请求/响应映射与归一化。

所有未核实的真实服务商字段集中在本文件（标注 verified:false），AC-107 冒烟时只改这里。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from ..util import now_iso, redact

TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "volcengine",
        "label": "火山方舟",
        "fetch_mode": "builtin_catalog",
        "default_base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "requires_base_url": False,
        "verified": False,
    },
    {
        "id": "minimax",
        "label": "MiniMax",
        "fetch_mode": "builtin_catalog",
        "default_base_url": "https://api.minimaxi.com/v1",
        "requires_base_url": False,
        "verified": False,
    },
    {
        "id": "openai_compat",
        "label": "OpenAI 兼容（自定义 base URL）",
        "fetch_mode": "auto",
        "default_base_url": None,
        "requires_base_url": True,
        "verified": False,
    },
]
TEMPLATE_BY_ID = {t["id"]: t for t in TEMPLATES}

_BUILTIN_ENTRIES: dict[str, list[dict[str, Any]]] = {
    "volcengine": [
        {
            "remote_id": "doubao-seedream-5-5-261028",
            "display_name": "Seedream 5.5",
            "kind": "image",
            "capabilities": {
                "modes": ["t2i"],
                "max_n": 4,
                "supports_refs": False,
                "max_refs": 0,
                "supports_seed": False,
                "supports_negative": False,
                "sizes": ["1K", "1.5K", "2K", "4K"],
            },
            "default_params": {"size": "2K", "n": 1},
            "verified": False,
            "note": "未核实：方舟是否支持 GET {base}/models 及请求/响应细节；仅按模板实现并用本地 mock 验证",
        }
    ],
    "minimax": [
        {
            "remote_id": "MiniMax-H3-Image",
            "display_name": "MiniMax H3 Image",
            "kind": "image",
            "capabilities": {
                "modes": ["t2i", "edit"],
                "max_n": 4,
                "supports_refs": True,
                "max_refs": 1,
                "supports_seed": False,
                "supports_negative": False,
                "sizes": ["1024x1024", "1280x720", "720x1280"],
            },
            "default_params": {"size": "1024x1024", "n": 1},
            "verified": False,
            "note": "未核实：MiniMax 列模型接口（/models）与生图端点/响应形状；仅按模板实现并用本地 mock 验证",
        }
    ],
}

# 内置单价表首版为空（无官方核实价；O9/§13-8）。键：(template, remote_id) → 整数分。
BUILTIN_PRICE_TABLE: dict[tuple[str, str], int] = {}

_IMAGE_KEYWORD_RE = re.compile(
    r"seedream|seededit|doubao.*(seed|image)|flux|stable[-_]?diffusion|sdxl|sd3|dall-?e|gpt-image|imagen|"
    r"qwen-image|wanx|kolors|hunyuan-image|minimax.*image|image[-_]?gen|text2image|t2i|i2i|edit",
    re.IGNORECASE,
)
_EDIT_KEYWORD_RE = re.compile(r"edit|i2i|seededit|kontext", re.IGNORECASE)

PROBE_UNVERIFIED_NOTE = "该服务商未提供可用的 ¥0 列模型探针；保留内置官方目录，密钥将在首次真实调用时验证"


def list_templates() -> dict[str, Any]:
    out = []
    for t in TEMPLATES:
        item = dict(t)
        if t["fetch_mode"] == "builtin_catalog":
            item["builtin_catalog"] = [dict(e) for e in _BUILTIN_ENTRIES.get(t["id"], [])]
            item["probe"] = "GET {base_url}/models（Bearer，¥0 列模型探针；不支持时标为 unverified）"
        else:
            item["builtin_catalog"] = []
            item["probe"] = "拉取即探针：GET {base_url}/models（Bearer，¥0）"
        out.append(item)
    return {"templates": out}


def classify_kind(remote_id: str) -> str:
    return "image" if _IMAGE_KEYWORD_RE.search(str(remote_id or "")) else "other"


def capabilities_suggestion(remote_id: str, kind: str | None = None) -> dict[str, Any]:
    k = kind or classify_kind(remote_id)
    caps: dict[str, Any] = {
        "modes": ["t2i"],
        "max_n": 4,
        "supports_refs": False,
        "max_refs": 0,
        "supports_seed": False,
        "supports_negative": False,
        "sizes": ["1024x1024"],
    }
    if k == "image" and _EDIT_KEYWORD_RE.search(str(remote_id or "")):
        caps["modes"] = ["t2i", "edit"]
        caps["supports_refs"] = True
        caps["max_refs"] = 1
    return caps


def params_schema_for(remote_id: str, capabilities: dict[str, Any]) -> dict[str, Any]:
    caps = capabilities or {}
    sizes = [str(s) for s in (caps.get("sizes") or []) if str(s).strip()]
    if not sizes:
        sizes = ["1024x1024"]
    max_n = int(caps.get("max_n") or 4)
    params: list[dict[str, Any]] = [
        {
            "key": "size",
            "label": "尺寸",
            "type": "size",
            "default": sizes[0],
            "options": sizes,
            "allow_custom": True,
        },
        {"key": "n", "label": "张数", "type": "integer", "min": 1, "max": max_n, "default": 1},
    ]
    if caps.get("supports_seed"):
        params.append(
            {
                "key": "seed",
                "label": "随机种子",
                "type": "integer",
                "min": 0,
                "max": 2147483647,
                "nullable": True,
            }
        )
    if caps.get("supports_negative"):
        params.append({"key": "negative_prompt", "label": "负向词", "type": "textarea", "default": ""})
    basic_keys = [p["key"] for p in params if p["key"] in ("size", "n")]
    advanced_keys = [p["key"] for p in params if p["key"] not in ("size", "n")]
    groups = [{"id": "basic", "label": "基础", "params": basic_keys}]
    if advanced_keys:
        groups.append({"id": "advanced", "label": "高级（展开）", "collapsed": True, "params": advanced_keys})
    return {
        "version": 1,
        "groups": groups,
        "params": params,
        "raw_passthrough": {"enabled": False, "label": "不支持"},
    }


def default_params_for(remote_id: str, capabilities: dict[str, Any]) -> dict[str, Any]:
    caps = capabilities or {}
    sizes = [str(s) for s in (caps.get("sizes") or []) if str(s).strip()] or ["1024x1024"]
    return {"size": sizes[0], "n": 1}


def build_url(template: str, base_url: str) -> str:
    base = str(base_url or "").rstrip("/")
    if template == "minimax":
        return base + "/image_generation"
    return base + "/images/generations"


def backend_config_for(
    template: str,
    base_url: str,
    remote_id: str,
    capabilities: dict[str, Any],
    secret_name: str,
    unit_price_cents: int | None,
    *,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    caps = capabilities or {}
    headers = {
        "Authorization": "Bearer {{secret:%s}}" % secret_name,
        "Content-Type": "application/json",
    }
    body: dict[str, Any] = {"model": remote_id, "prompt": "{{positive}}"}
    if template == "volcengine":
        body["size"] = "{{param.size}}"
        body["response_format"] = "b64_json"
        body["watermark"] = False
        images_path = "data[].b64_json"
    elif template == "minimax":
        body["n"] = "{{param.n}}"
        body["size"] = "{{param.size}}"
        body["response_format"] = "base64"
        images_path = "data.image_base64[]"  # 未核实（或 data.image_urls[]）
    else:  # openai_compat
        body["n"] = "{{param.n}}"
        body["size"] = "{{param.size}}"
        body["response_format"] = "b64_json"
        images_path = "data[].b64_json"
    if caps.get("supports_seed"):
        body["seed"] = "{{param.seed}}"
    if caps.get("supports_negative"):
        body["negative_prompt"] = "{{negative}}"
    cfg: dict[str, Any] = {
        "kind": "http_json",
        "method": "POST",
        "url": build_url(template, base_url),
        "headers": headers,
        "body_template": body,
        "response": {
            "images_path": images_path,
            "error_path": "error",
            "message_path": "error.message",
        },
        "timeout_s": float(timeout_s or 30.0),
        "provider": template,
        "model": remote_id,
    }
    if unit_price_cents is not None:
        cfg["pricing"] = {"unit_cny": round(int(unit_price_cents) / 100.0, 4)}
    return cfg


def slug_key(provider_id: int, remote_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(remote_id or "").lower()).strip("-")
    if not slug:
        slug = "model"
    prefix = "p%d-" % int(provider_id)
    max_len = 60
    base = prefix + slug
    return base[:max_len].rstrip("-") or ("p%d-model" % int(provider_id))


def price_suggestion(template: str, remote_id: str, metadata: dict[str, Any] | None = None) -> tuple[int | None, str | None]:
    """单价建议（O9 只读）：服务商元数据带价 → 内置单价表 → 无单价记录。"""
    if isinstance(metadata, dict):
        for key in ("unit_price_cents", "price_cents"):
            v = metadata.get(key)
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                return int(v), "provider_metadata"
        pricing = metadata.get("pricing")
        if isinstance(pricing, dict):
            v = pricing.get("unit_price_cents")
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                return int(v), "provider_metadata"
    table_val = BUILTIN_PRICE_TABLE.get((template, remote_id))
    if table_val is not None:
        if isinstance(table_val, dict):
            v = table_val.get("unit_price_cents")
            if isinstance(v, int) and v >= 0:
                return int(v), "builtin_table"
        elif isinstance(table_val, int) and not isinstance(table_val, bool) and table_val >= 0:
            return int(table_val), "builtin_table"
    return None, None


def _redact_err(text: str, api_key: str) -> str:
    return redact(text, [api_key] if api_key else [], 300)


def _test_result(
    status: str,
    *,
    ok: bool,
    detail: dict[str, Any] | None = None,
    error: dict[str, str] | None = None,
    tested_at: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": bool(ok),
        "status": status,
        "detail": detail or {},
        "tested_at": tested_at or now_iso(),
    }
    if error:
        out["error"] = error
    return out


def probe(template: str, base_url: str, api_key: str, *, timeout_s: float = 10.0) -> dict[str, Any]:
    """¥0 探针：GET {base}/models（Bearer）。返回 TestResult。"""
    url = str(base_url or "").rstrip("/") + "/models"
    headers = {"Authorization": "Bearer %s" % api_key} if api_key else {}
    is_builtin = TEMPLATE_BY_ID.get(template, {}).get("fetch_mode") == "builtin_catalog"
    if not str(base_url or "").strip():
        return _test_result(
            "failed", ok=False, error={"code": "provider_unreachable", "message": "未配置 base URL"}
        )
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=False) as hc:
            resp = hc.get(url, headers=headers)
    except httpx.TimeoutException:
        return _test_result(
            "failed", ok=False, error={"code": "provider_timeout", "message": "连接服务商超时，请检查网络或稍后重试"}
        )
    except Exception:  # noqa: BLE001 — 网络/DNS/连接失败
        return _test_result(
            "failed",
            ok=False,
            error={"code": "provider_unreachable", "message": "无法连接到服务商，请检查网络或 base URL"},
        )
    code = int(resp.status_code)
    if 200 <= code < 300:
        return _test_result("ok", ok=True, detail={"http_status": code})
    if code in (401, 403):
        return _test_result(
            "failed",
            ok=False,
            detail={"http_status": code},
            error={
                "code": "provider_auth_failed",
                "message": "API key 无效或无权限（服务商返回 %d）" % code,
            },
        )
    if code in (404, 405, 501):
        if is_builtin:
            return _test_result(
                "unverified",
                ok=False,
                detail={"http_status": code, "note": PROBE_UNVERIFIED_NOTE},
            )
        return _test_result(
            "failed",
            ok=False,
            detail={"http_status": code},
            error={"code": "provider_not_found", "message": "接口地址不存在，请检查 base URL（服务商返回 %d）" % code},
        )
    return _test_result(
        "failed",
        ok=False,
        detail={"http_status": code},
        error={"code": "provider_http_error", "message": "服务商返回错误（HTTP %d）" % code},
    )


def normalize_candidate(
    template: str,
    remote_id: str,
    *,
    display_name: str | None = None,
    kind: str | None = None,
    capabilities: dict[str, Any] | None = None,
    default_params: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    verified: bool = False,
    note: str | None = None,
    imported_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    k = kind or classify_kind(remote_id)
    caps = capabilities or capabilities_suggestion(remote_id, k)
    # 归一化 capabilities 到合法形状
    normalized_caps = {
        "modes": list(caps.get("modes") or ["t2i"]),
        "max_n": int(caps.get("max_n") or 4),
        "supports_refs": bool(caps.get("supports_refs")),
        "max_refs": int(caps.get("max_refs") or 0),
        "supports_seed": bool(caps.get("supports_seed")),
        "supports_negative": bool(caps.get("supports_negative")),
        "sizes": list(caps.get("sizes") or ["1024x1024"]),
    }
    schema = params_schema_for(remote_id, normalized_caps)
    defaults = default_params or default_params_for(remote_id, normalized_caps)
    unit, source = price_suggestion(template, remote_id, metadata)
    imported_map = imported_map or {}
    out: dict[str, Any] = {
        "remote_id": remote_id,
        "display_name_suggested": display_name or remote_id,
        "kind": k,
        "capabilities_suggested": normalized_caps,
        "params_schema_suggested": schema,
        "default_params_suggested": defaults,
        "unit_price_cents_suggested": unit,
        "price_source_suggested": source,
        "already_imported": remote_id in imported_map,
        "model_key_if_imported": imported_map.get(remote_id),
        "verified": bool(verified),
    }
    if note:
        out["note"] = note
    return out


def builtin_candidates(template: str, imported_map: dict[str, str] | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in _BUILTIN_ENTRIES.get(template, []):
        out.append(
            normalize_candidate(
                template,
                str(e["remote_id"]),
                display_name=e.get("display_name"),
                kind=e.get("kind") or "image",
                capabilities=e.get("capabilities"),
                default_params=e.get("default_params"),
                metadata=e,
                verified=bool(e.get("verified")),
                note=e.get("note"),
                imported_map=imported_map,
            )
        )
    return out


def fetch_auto_models(template: str, base_url: str, api_key: str, *, timeout_s: float = 10.0) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """openai_compat：GET {base}/models → data[].id。返回 (test_result, 原始候选列表)。"""
    url = str(base_url or "").rstrip("/") + "/models"
    headers = {"Authorization": "Bearer %s" % api_key} if api_key else {}
    if not str(base_url or "").strip():
        return (
            _test_result("failed", ok=False, error={"code": "provider_unreachable", "message": "未配置 base URL"}),
            [],
        )
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=False) as hc:
            resp = hc.get(url, headers=headers)
    except httpx.TimeoutException:
        return (
            _test_result("failed", ok=False, error={"code": "provider_timeout", "message": "连接服务商超时，请检查网络或稍后重试"}),
            [],
        )
    except Exception:  # noqa: BLE001
        return (
            _test_result("failed", ok=False, error={"code": "provider_unreachable", "message": "无法连接到服务商，请检查网络或 base URL"}),
            [],
        )
    code = int(resp.status_code)
    if code in (401, 403):
        return (
            _test_result(
                "failed",
                ok=False,
                detail={"http_status": code},
                error={"code": "provider_auth_failed", "message": "API key 无效或无权限（服务商返回 %d）" % code},
            ),
            [],
        )
    if code in (404, 405, 501):
        return (
            _test_result(
                "failed",
                ok=False,
                detail={"http_status": code},
                error={"code": "provider_not_found", "message": "接口地址不存在，请检查 base URL（服务商返回 %d）" % code},
            ),
            [],
        )
    if not (200 <= code < 300):
        return (
            _test_result(
                "failed",
                ok=False,
                detail={"http_status": code},
                error={"code": "provider_http_error", "message": "服务商返回错误（HTTP %d）" % code},
            ),
            [],
        )
    try:
        payload = resp.json()
    except Exception:
        return (
            _test_result(
                "failed",
                ok=False,
                detail={"http_status": code},
                error={"code": "provider_http_error", "message": "服务商返回的内容不是合法 JSON（HTTP %d）" % code},
            ),
            [],
        )
    data = payload.get("data") if isinstance(payload, dict) else None
    entries: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                entries.append(item)
            elif isinstance(item, str) and item.strip():
                entries.append({"id": item.strip()})
    return _test_result("ok", ok=True, detail={"http_status": code, "count": len(entries)}), entries


__all__ = [
    "BUILTIN_PRICE_TABLE",
    "PROBE_UNVERIFIED_NOTE",
    "TEMPLATES",
    "TEMPLATE_BY_ID",
    "backend_config_for",
    "builtin_candidates",
    "build_url",
    "capabilities_suggestion",
    "classify_kind",
    "default_params_for",
    "fetch_auto_models",
    "list_templates",
    "normalize_candidate",
    "params_schema_for",
    "price_suggestion",
    "probe",
    "slug_key",
]
