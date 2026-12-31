"""生成组/批次服务（item 472 §4.4 D1–D11、§8）：生成面板、预估、多模型生成组、进度、详情与默认沿用。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..api.errors import ApiError, conflict, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..util import now_iso, safe_join_inside
from . import models as models_svc
from . import wb_images as images_svc
from . import wb_projects as projects_svc
from . import wb_usage as wb_usage_svc
from .audit import audit_event
from .wb_chat import draft_dict

MAX_MODELS = 4
MAX_N = 4
REMOTE_PLACEHOLDER_RE = None  # lazy import in _template_placeholders


def _loads(text: Any, default: Any) -> Any:
    try:
        return json.loads(text or "")
    except Exception:
        return default


# ================================================================ 模型面板
def _image_capable(row: sqlite3.Row | dict, model: dict[str, Any]) -> bool:
    caps = model.get("capabilities") or {}
    if model.get("backend_kind") not in models_svc.IMAGE_BACKEND_KINDS:
        return False
    return bool(caps.get("modes"))


def model_panel(conn: sqlite3.Connection, settings: Settings, row: sqlite3.Row | dict, secrets: Any) -> dict[str, Any]:
    model = models_svc.parse_model_row(row, secrets=secrets)
    caps = model.get("capabilities") or {}
    row_d = dict(row)
    snap = {
        "provider_config_id": row_d.get("provider_config_id"),
        "provider": row_d.get("provider"),
    }
    provider_id, provider_name = images_svc.provider_info(conn, snap)
    unit = row_d.get("unit_price_cents")
    unit = int(unit) if unit is not None else None
    price_source = row_d.get("price_source")
    max_n_cap = int(caps.get("max_n") or 1)
    max_n_effective = min(MAX_N, max(1, max_n_cap), max(1, int(settings.max_n)))
    secret_configured = model.get("secret_configured")
    secret_configured = bool(secret_configured) if secret_configured is not None else True
    return {
        "key": model["key"],
        "display_name": model["display_name"],
        "provider": provider_id,
        "provider_name": provider_name,
        "model_name": model.get("model_name") or (model.get("backend_config") or {}).get("model") or model["key"],
        "backend_kind": model.get("backend_kind"),
        "model_source": row_d.get("model_source") or "manual",
        "capabilities": {
            "modes": list(caps.get("modes") or []),
            "max_n": max_n_cap,
            "supports_refs": bool(caps.get("supports_refs")),
            "max_refs": int(caps.get("max_refs") or 0),
            "supports_seed": bool(caps.get("supports_seed")),
            "supports_negative": bool(caps.get("supports_negative")),
            "sizes": list(caps.get("sizes") or []),
        },
        "capability_tags": model.get("capability_tags") or [],
        "params_schema": model.get("params_schema") or {},
        "default_params": model.get("default_params") or {},
        "unit_price_cents": unit,
        "price_source": price_source,
        "price_display": ("¥%.2f / 张" % (unit / 100.0)) if unit is not None else "无单价记录",
        "max_n_effective": max_n_effective,
        "secret_configured": secret_configured,
    }


def _panel_models(conn: sqlite3.Connection, settings: Settings) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM model_configs ORDER BY is_default DESC, id ASC").fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        if not row["enabled"]:
            continue
        if (row["model_source"] or "manual") == "placeholder":
            continue
        model = models_svc.parse_model_row(row, secrets=settings.secrets)
        if not _image_capable(row, model):
            continue
        if model.get("secret_configured") is False:
            continue
        try:
            out.append(model_panel(conn, settings, row, settings.secrets))
        except ApiError:
            raise
    return out


def list_panel_models(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    return {"models": _panel_models(conn, settings), "limits": {"max_models": MAX_MODELS, "max_n_per_model": MAX_N}}


def get_generation_panel(
    conn: sqlite3.Connection, settings: Settings, fid: int, *, based_on_image_id: int | None = None
) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    models = _panel_models(conn, settings)
    cur = projects_svc.current_version_row(conn, int(fid))
    versions = conn.execute(
        "SELECT * FROM folder_finalized_versions WHERE folder_id=? ORDER BY version_no DESC", (int(fid),)
    ).fetchall()
    version_items = [
        {
            "id": int(v["id"]),
            "version_no": int(v["version_no"]),
            "label": "v%d" % int(v["version_no"]),
            "finalized_at": v["finalized_at"],
        }
        for v in versions
    ]
    payload: dict[str, Any] = {
        "models": models,
        "limits": {"max_models": MAX_MODELS, "max_n_per_model": MAX_N},
        "default_selection": projects_svc.default_selection(conn, int(fid)),
        "current_version": _version_full(cur) if cur is not None else None,
        "versions": version_items,
        "can_generate": {
            "ok": cur is not None,
            "reason": None if cur is not None else "请先和 bot 对话并敲定提示词",
        },
    }
    if based_on_image_id is not None:
        payload["based_on"] = _based_on_info(conn, fid, int(based_on_image_id), models)
    return payload


def _version_full(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "folder_id": int(d["folder_id"]),
        "version_no": int(d["version_no"]),
        "positive": d["positive"],
        "negative": d["negative"] or "",
        "note": d["note"] or "",
        "source_draft_id": d.get("source_draft_id"),
        "finalized_by": d["finalized_by"] or "主人",
        "finalized_by_type": d["finalized_by_type"] or "owner",
        "finalized_at": d["finalized_at"],
        "label": "v%d" % int(d["version_no"]),
    }


def _based_on_info(
    conn: sqlite3.Connection, fid: int, iid: int, models: list[dict[str, Any]]
) -> dict[str, Any]:
    ref_supported = any(
        (m["capabilities"].get("supports_refs") and "edit" in (m["capabilities"].get("modes") or []))
        for m in models
    )
    ref_info = {
        "ok": ref_supported,
        "reason": None if ref_supported else "模型不支持参考图/改图",
    }
    notice = "同参数重跑不保证与原图逐像素一致"
    row = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(iid),)).fetchone()
    if row is None or row["status"] != "succeeded":
        return {
            "image_id": int(iid),
            "valid": False,
            "reason": "来源图不存在或未成功生成",
            "direct_url": None,
            "source_image_id": None,
            "source_generation_id": None,
            "prompt": None,
            "recorded": {},
            "ref_supported": ref_info,
            "notice": notice,
        }
    gen = conn.execute("SELECT * FROM generations WHERE id=?", (int(row["generation_id"]),)).fetchone()
    in_folder = gen is not None and gen["folder_id"] is not None and int(gen["folder_id"]) == int(fid)
    if not in_folder:
        return {
            "image_id": int(iid),
            "valid": False,
            "reason": "来源图不属于当前文件夹",
            "direct_url": None,
            "source_image_id": int(iid),
            "source_generation_id": int(gen["id"]) if gen is not None else None,
            "prompt": None,
            "recorded": {},
            "ref_supported": ref_info,
            "notice": notice,
        }
    ctx = images_svc.item_context(conn, row)
    p_info = images_svc.prompt_info(conn, gen)
    raw = _loads(gen["api_params_json"], {})
    recorded = raw.get("recorded") if isinstance(raw, dict) and isinstance(raw.get("recorded"), dict) else {}
    if gen["folder_id"] is not None:
        frow, prow = projects_svc.folder_is_active(conn, int(gen["folder_id"]))
        direct = projects_svc.image_direct_url(
            int(prow["id"]) if prow else None, int(frow["id"]) if frow else None, int(iid)
        )
    else:
        direct = "/i/%d" % int(iid)
    return {
        "image_id": int(iid),
        "valid": True,
        "reason": None,
        "direct_url": direct,
        "source_image_id": int(iid),
        "source_generation_id": int(gen["id"]),
        "prompt": {
            "source": p_info["source"],
            "version_no": p_info["version_no"],
            "version_id": p_info["version_id"],
            "label": p_info["label"],
            "positive": p_info["positive"],
            "negative": p_info["negative"],
        },
        "recorded": recorded,
        "ref_supported": ref_info,
        "notice": notice,
    }


def get_generation_defaults(conn: sqlite3.Connection, settings: Settings, fid: int) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    return projects_svc.default_selection(conn, int(fid))


# ================================================================ 共享校验
def _validate_items_structure(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list) or not raw_items:
        raise unprocessable("items_required", "请至少选择 1 个模型", {})
    if len(raw_items) > MAX_MODELS:
        raise unprocessable(
            "too_many_models",
            "单次最多选 %d 个模型" % MAX_MODELS,
            {"count": len(raw_items), "max": MAX_MODELS},
        )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in raw_items:
        if not isinstance(it, dict):
            raise unprocessable("validation_error", "items 元素必须是对象", {})
        mk = it.get("model_key")
        if not isinstance(mk, str) or not mk.strip():
            raise unprocessable("validation_error", "model_key 必填", {})
        mk = mk.strip()
        if mk in seen:
            raise unprocessable("duplicate_model", "同一模型不能重复选择：%s" % mk, {"model_key": mk})
        seen.add(mk)
        n = it.get("n")
        if n is None:
            n = 1
        if isinstance(n, bool) or not isinstance(n, int) or n < 1 or n > MAX_N:
            raise unprocessable("invalid_n", "张数必须是 1–4 的整数", {"model_key": mk, "n": n})
        params = it.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise unprocessable("validation_error", "params 必须是对象", {"model_key": mk})
        out.append({"model_key": mk, "n": int(n), "params": dict(params)})
    return out


def _secret_missing_or_conflict(conn: sqlite3.Connection, model: dict[str, Any], settings: Settings) -> None:
    from ..secrets import SecretStoreError, SecretStoreUnavailableError

    try:
        missing = models_svc.required_missing_secrets(model, settings.secrets)
    except SecretStoreUnavailableError as e:
        raise conflict("secret_keychain_unavailable", str(e), {"model_key": model["key"]})
    except SecretStoreError as e:
        raise conflict("secret_store_untrusted", str(e), {"model_key": model["key"]})
    if missing:
        raise conflict(
            "model_secret_missing",
            "模型「%s」还没配置密钥 %s，请先到 系统配置 → 服务商 配置密钥。" % (model.get("display_name") or model["key"], "、".join(missing)),
            {"model_key": model["key"], "secret_names": missing},
        )


def _load_item_models(conn: sqlite3.Connection, settings: Settings, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in items:
        mk = it["model_key"]
        row = conn.execute("SELECT * FROM model_configs WHERE key=?", (mk,)).fetchone()
        if row is None:
            raise not_found("模型配置不存在：%s" % mk, "model_not_found", {"model_key": mk})
        model = models_svc.parse_model_row_raw(row)
        source = row["model_source"] or "manual"
        if not row["enabled"] or source == "placeholder":
            raise conflict(
                "model_disabled",
                "模型「%s」不可用（已停用或为占位模型）" % (model.get("display_name") or mk),
                {"model_key": mk, "enabled": bool(row["enabled"]), "model_source": source},
            )
        caps = model.get("capabilities") or {}
        if not _image_capable(row, model):
            raise conflict(
                "model_not_image",
                "模型「%s」不支持生图/改图" % (model.get("display_name") or mk),
                {"model_key": mk, "capabilities": caps},
            )
        max_cap = min(MAX_N, max(1, int(caps.get("max_n") or 1)), max(1, int(settings.max_n)))
        if it["n"] > max_cap:
            raise unprocessable(
                "n_exceeds_model_max",
                "模型「%s」张数不能超过 %d 张" % (model.get("display_name") or mk, max_cap),
                {"model_key": mk, "n": it["n"], "max_n": max_cap},
            )
        _secret_missing_or_conflict(conn, model, settings)
        out.append({**it, "row": dict(row), "model": model})
    return out


def _resolve_prompt(conn: sqlite3.Connection, fid: int, body: dict[str, Any]) -> dict[str, Any]:
    source = body.get("prompt_source")
    if source not in ("finalized", "bot_draft"):
        raise unprocessable("validation_error", "prompt_source 必须是 finalized 或 bot_draft", {"prompt_source": source})
    if source == "finalized":
        vid = body.get("version_id")
        if vid is None:
            vrow = projects_svc.current_version_row(conn, int(fid))
            if vrow is None:
                raise conflict("no_finalized_version", "请先在对话中敲定提示词", {"folder_id": int(fid)})
        else:
            if isinstance(vid, bool) or not isinstance(vid, int):
                raise unprocessable("validation_error", "version_id 必须是整数", {})
            vrow = conn.execute("SELECT * FROM folder_finalized_versions WHERE id=?", (int(vid),)).fetchone()
            if vrow is None:
                raise not_found("版本不存在", "version_not_found", {"version_id": int(vid)})
            if int(vrow["folder_id"]) != int(fid):
                raise unprocessable(
                    "version_not_in_folder",
                    "该敲定版本不属于当前文件夹",
                    {"version_id": int(vid), "folder_id": int(fid)},
                )
        return {
            "source": "finalized",
            "positive": vrow["positive"],
            "negative": vrow["negative"] or "",
            "version_id": int(vrow["id"]),
            "version_no": int(vrow["version_no"]),
            "draft_id": None,
            "owner_finalized": 1,
        }
    did = body.get("draft_id")
    if did is None or isinstance(did, bool) or not isinstance(did, int):
        raise unprocessable("draft_not_in_folder", "prompt_source=bot_draft 时必须提供该文件夹内的 draft_id", {})
    drow = conn.execute("SELECT * FROM folder_drafts WHERE id=?", (int(did),)).fetchone()
    if drow is None:
        raise not_found("草稿不存在", "draft_not_found", {"draft_id": int(did)})
    if int(drow["folder_id"]) != int(fid):
        raise unprocessable("draft_not_in_folder", "该草稿不属于当前文件夹", {"draft_id": int(did), "folder_id": int(fid)})
    if drow["status"] != "draft":
        raise conflict(
            "draft_not_draft",
            "只有草稿状态的草稿可以用于生成（当前：%s）" % drow["status"],
            {"draft_id": int(did), "status": drow["status"]},
        )
    return {
        "source": "bot_draft",
        "positive": drow["positive"],
        "negative": drow["negative"] or "",
        "version_id": None,
        "version_no": None,
        "draft_id": int(drow["id"]),
        "owner_finalized": 0,
    }


def _validate_origin_basic(conn: sqlite3.Connection, fid: int, body: dict[str, Any]) -> dict[str, Any]:
    origin_type = body.get("origin_type") or "first"
    if origin_type not in ("first", "regenerate", "based_on_image"):
        raise unprocessable(
            "validation_error",
            "origin_type 只能是 first / regenerate / based_on_image",
            {"origin_type": origin_type},
        )
    reuse = bool(body.get("reuse_recorded_params"))
    use_ref = bool(body.get("use_ref_image"))
    if origin_type != "based_on_image" and (reuse or use_ref):
        raise unprocessable(
            "origin_flag_invalid",
            "reuse_recorded_params / use_ref_image 仅在基于某图再生成时可用",
            {"origin_type": origin_type},
        )
    info: dict[str, Any] = {
        "origin_type": origin_type,
        "source_image_id": None,
        "source_generation_id": None,
        "reuse_recorded_params": False,
        "use_ref_image": False,
        "source_item": None,
        "source_gen": None,
        "recorded": {},
        "upload_info": None,
    }
    if origin_type != "based_on_image":
        return info
    sid = body.get("source_image_id")
    if sid is None or isinstance(sid, bool) or not isinstance(sid, int):
        raise unprocessable("source_image_invalid", "基于某图再生成必须提供 source_image_id（来源图 id）", {})
    srow = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(sid),)).fetchone()
    if srow is None or srow["status"] != "succeeded":
        raise unprocessable(
            "source_image_invalid",
            "来源图不存在或未成功生成",
            {"source_image_id": int(sid)},
        )
    sgen = conn.execute("SELECT * FROM generations WHERE id=?", (int(srow["generation_id"]),)).fetchone()
    if sgen is None or sgen["folder_id"] is None or int(sgen["folder_id"]) != int(fid):
        raise unprocessable(
            "source_image_invalid",
            "来源图不属于当前文件夹",
            {"source_image_id": int(sid), "folder_id": int(fid)},
        )
    raw = _loads(sgen["api_params_json"], {})
    recorded = raw.get("recorded") if isinstance(raw, dict) and isinstance(raw.get("recorded"), dict) else {}
    info.update(
        {
            "source_image_id": int(sid),
            "source_generation_id": int(sgen["id"]),
            "reuse_recorded_params": reuse,
            "use_ref_image": use_ref,
            "source_item": dict(srow),
            "source_gen": dict(sgen),
            "recorded": recorded,
        }
    )
    return info


def _materialize_ref_upload(conn: sqlite3.Connection, settings: Settings, source_item: dict[str, Any]) -> dict[str, Any]:
    rel = source_item.get("output_rel_path")
    if not rel:
        raise unprocessable("source_image_invalid", "来源图没有可用产物文件", {"source_image_id": int(source_item["id"])})
    try:
        path = safe_join_inside(settings.home, str(rel))
    except ValueError:
        raise unprocessable("source_image_invalid", "来源图产物路径越界", {})
    if not path.is_file():
        raise unprocessable("source_image_invalid", "来源图产物文件缺失", {"source_image_id": int(source_item["id"])})
    sha = str(source_item.get("sha256") or "")
    ts = now_iso()
    row = conn.execute("SELECT * FROM uploads WHERE sha256=?", (sha,)).fetchone()
    if row is not None:
        conn.execute("UPDATE uploads SET last_used_at=? WHERE id=?", (ts, int(row["id"])))
        return {"image_id": int(source_item["id"]), "upload_id": int(row["id"])}
    cur = conn.execute(
        """INSERT INTO uploads(sha256, rel_path, mime, bytes, width, height, purpose, last_used_at, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            sha,
            str(rel),
            str(source_item.get("mime") or "image/png"),
            int(source_item.get("bytes") or path.stat().st_size),
            source_item.get("width"),
            source_item.get("height"),
            "edit_ref",
            ts,
            ts,
        ),
    )
    return {"image_id": int(source_item["id"]), "upload_id": int(cur.lastrowid)}


def _check_ref_support(models: list[dict[str, Any]]) -> None:
    for it in models:
        model = it["model"]
        caps = model.get("capabilities") or {}
        modes = caps.get("modes") or []
        if not caps.get("supports_refs") or "edit" not in modes:
            raise unprocessable(
                "ref_image_not_supported",
                "模型「%s」不支持参考图/改图，不能开启「引用此图作为参考图」" % (model.get("display_name") or it["model_key"]),
                {"model_key": it["model_key"]},
            )


def _schema_param_keys(model: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for p in ((model.get("params_schema") or {}).get("params") or []):
        if isinstance(p, dict) and p.get("key"):
            out[str(p["key"])] = p
    return out


def _capability_allows_key(model: dict[str, Any], key: str, value: Any) -> tuple[bool, str]:
    caps = model.get("capabilities") or {}
    schema_map = _schema_param_keys(model)
    if key not in schema_map:
        return False, "模型不支持参数 %s" % key
    spec = schema_map[key]
    sw = spec.get("show_when")
    if isinstance(sw, dict) and sw.get("capability") and not caps.get(sw["capability"]):
        return False, "模型不支持参数 %s" % key
    if key == "seed":
        if not caps.get("supports_seed"):
            return False, "模型不支持随机种子"
    if key == "negative_prompt":
        if not caps.get("supports_negative"):
            return False, "模型不支持负向词"
    if key == "size":
        sizes = caps.get("sizes") or []
        size_policy = caps.get("size_policy")
        if sizes and isinstance(value, str) and value not in sizes and not size_policy:
            return False, "模型不支持尺寸 %s" % value
    return True, ""


def _build_model_params(
    model: dict[str, Any],
    item_params: dict[str, Any],
    *,
    n: int,
    reuse: bool,
    recorded_source: dict[str, Any],
) -> tuple[dict[str, Any], int, list[dict[str, Any]]]:
    base = dict(item_params or {})
    not_applicable: list[dict[str, Any]] = []
    if reuse and recorded_source:
        for key, val in recorded_source.items():
            if key in ("n", "model", "mode"):
                continue
            if key in base:
                continue
            ok, reason = _capability_allows_key(model, key, val)
            if ok:
                base[key] = val
            else:
                not_applicable.append({"key": key, "value": val, "reason": reason})
    merged, n_final = models_svc.merge_and_validate_params(model, base, n=n)
    return merged, n_final, not_applicable


# ---------------------------------------------------------------- api_params
def _walk_strings(obj: Any):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_strings(v)


def _template_placeholders(backend_config: Any) -> tuple[set[str], bool]:
    import re

    param_re = re.compile(r"\{\{param\.([a-zA-Z_][a-zA-Z0-9_]*)\}\}")
    params: set[str] = set()
    has_negative = False
    for s in _walk_strings(backend_config):
        for m in param_re.finditer(s):
            params.add(m.group(1))
        if "{{negative}}" in s:
            has_negative = True
    return params, has_negative


def _build_api_params(
    model: dict[str, Any],
    merged: dict[str, Any],
    *,
    n: int,
    mode: str,
    prompt_negative: str,
    not_applicable: list[dict[str, Any]],
    origin: dict[str, Any],
    ref_image: dict[str, Any] | None,
) -> dict[str, Any]:
    backend_kind = model.get("backend_kind")
    backend = model.get("backend_config") or {}
    recorded: dict[str, Any] = {}
    if backend_kind == "http_json":
        referenced, has_negative = _template_placeholders(backend)
        for key in referenced:
            if key == "n":
                recorded["n"] = int(n)
            elif key in merged and merged[key] is not None:
                recorded[key] = merged[key]
        if has_negative:
            recorded["negative_prompt"] = prompt_negative or ""
        model_const = backend.get("model") or model.get("model_name")
        if model_const:
            recorded["model"] = str(model_const)
        recorded.setdefault("n", int(n))
        recorded["mode"] = mode
    elif backend_kind == "paid_imagegen":
        if merged.get("size") is not None:
            recorded["size"] = merged.get("size")
        recorded["mode"] = mode
        recorded["n"] = int(n)
        recorded["model"] = str(model.get("model_name") or backend.get("model") or model.get("key") or "")
    else:  # comfyui
        schema_map = _schema_param_keys(model)
        for key in schema_map:
            if key in merged and merged[key] is not None:
                recorded[key] = merged[key]
        if merged.get("size") is not None:
            recorded.setdefault("size", merged.get("size"))
        recorded["mode"] = mode
        recorded["n"] = int(n)
        recorded["model"] = str(model.get("model_name") or model.get("key") or "")
    return {
        "version": 1,
        "recorded": recorded,
        "not_applicable": not_applicable,
        "reused_from_generation_id": (
            origin.get("source_generation_id") if origin.get("reuse_recorded_params") else None
        ),
        "ref_image": ref_image,
        "source": "submitted",
    }


def _prepare_all(
    conn: sqlite3.Connection,
    settings: Settings,
    fid: int,
    body: dict[str, Any],
    *,
    require_prompt: bool,
    materialize_ref: bool = True,
) -> dict[str, Any]:
    raw_items = body.get("items")
    items = _validate_items_structure(raw_items)
    models = _load_item_models(conn, settings, items)
    prompt = None
    if require_prompt or body.get("prompt_source") is not None:
        prompt = _resolve_prompt(conn, fid, body)
    origin = _validate_origin_basic(conn, fid, body)
    ref_image = None
    use_ref = bool(origin.get("use_ref_image"))
    if use_ref:
        _check_ref_support(models)
        if materialize_ref:
            ref_image = _materialize_ref_upload(conn, settings, origin["source_item"])
    for it in models:
        model = it["model"]
        merged, n_final, not_applicable = _build_model_params(
            model,
            it["params"],
            n=it["n"],
            reuse=bool(origin.get("reuse_recorded_params")),
            recorded_source=origin.get("recorded") or {},
        )
        it["merged"] = merged
        it["n_final"] = n_final
        it["not_applicable"] = not_applicable
        it["mode"] = "edit" if use_ref else "t2i"
        row = it["row"]
        unit = row.get("unit_price_cents")
        it["unit_price_cents"] = int(unit) if unit is not None else None
        it["price_source"] = row.get("price_source")
        it["est_amount_cents"] = (
            int(unit) * int(n_final) if unit is not None else None
        )
        it["api_params"] = _build_api_params(
            model,
            merged,
            n=int(n_final),
            mode=it["mode"],
            prompt_negative=(prompt["negative"] if prompt is not None else ""),
            not_applicable=not_applicable,
            origin=origin,
            ref_image=ref_image,
        )
    return {"items": models, "prompt": prompt, "origin": origin, "ref_image": ref_image}


# ================================================================ D4 预估
def estimate_group(conn: sqlite3.Connection, settings: Settings, fid: int, body: dict[str, Any]) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    # 只读估价：不物化 uploads、不写库（无副作用）
    prepared = _prepare_all(conn, settings, fid, body, require_prompt=False, materialize_ref=False)
    items_out: list[dict[str, Any]] = []
    est_total = 0
    any_priced = False
    unpriced_count = 0
    total_count = 0
    warnings: list[str] = []
    for it in prepared["items"]:
        display = it["model"].get("display_name") or it["model_key"]
        unit = it["unit_price_cents"]
        amount = it["est_amount_cents"]
        unpriced = unit is None
        if unpriced:
            unpriced_count += 1
        else:
            any_priced = True
            est_total += int(amount or 0)
        total_count += int(it["n_final"])
        items_out.append(
            {
                "model_key": it["model_key"],
                "display_name": display,
                "n": int(it["n_final"]),
                "unit_price_cents": unit,
                "amount_cents": amount,
                "unpriced": unpriced,
            }
        )
    if unpriced_count:
        warnings.append("有 %d 个模型无单价记录，不计入预估金额" % unpriced_count)
    if prepared["origin"].get("reuse_recorded_params"):
        warnings.append("已沿用来源批次记录的参数；同参数重跑不保证与原图逐像素一致")
    if prepared["origin"].get("use_ref_image"):
        warnings.append("引用来源图作为参考图（edit 模式）")
    return {
        "items": items_out,
        "total_count": total_count,
        "est_total_cents": int(est_total) if any_priced else None,
        "unpriced_count": unpriced_count,
        "warnings": warnings,
    }


# ================================================================ D5 提交生成组
def submit_group(
    conn: sqlite3.Connection,
    settings: Settings,
    fid: int,
    actor,
    body: dict[str, Any],
    *,
    queue=None,
) -> tuple[int, dict[str, Any]]:
    projects_svc.get_folder_row(conn, fid)
    # 1) client_token 幂等
    token = body.get("client_token")
    if not isinstance(token, str) or not token.strip():
        raise unprocessable("validation_error", "client_token 必填（幂等键）", {})
    token = token.strip()
    if len(token) > 200:
        raise unprocessable("validation_error", "client_token 最长 200 字符", {})
    existing = conn.execute("SELECT * FROM generation_groups WHERE client_token=?", (token,)).fetchone()
    if existing is not None:
        if int(existing["folder_id"]) != int(fid):
            raise conflict(
                "duplicate_token",
                "client_token 已用于其他文件夹的生成组",
                {"group_id": int(existing["id"]), "folder_id": int(existing["folder_id"])},
            )
        return 200, _submit_response(conn, settings, int(existing["id"]), duplicate=True)
    # 2)–8) 校验
    prepared = _prepare_all(conn, settings, fid, body, require_prompt=True)
    prompt = prepared["prompt"]
    origin = prepared["origin"]
    items = prepared["items"]
    ref_image = prepared["ref_image"]
    ts = now_iso()
    initiator_type = "owner" if actor.kind == "owner" else "bot"
    initiator_name = actor.name
    request_json = {
        "items": [{"model_key": it["model_key"], "n": int(it["n_final"])} for it in items],
        "prompt_source": prompt["source"],
        "version_id": prompt["version_id"],
        "draft_id": prompt["draft_id"],
        "origin_type": origin["origin_type"],
        "source_image_id": origin["source_image_id"],
        "reuse_recorded_params": bool(origin["reuse_recorded_params"]),
        "use_ref_image": bool(origin["use_ref_image"]),
    }
    try:
        with tx(conn):
            max_seq = conn.execute(
                "SELECT COALESCE(MAX(seq_in_folder), 0) AS m FROM generation_groups WHERE folder_id=?",
                (int(fid),),
            ).fetchone()
            seq_in_folder = int(max_seq["m"] or 0) + 1
            cur = conn.execute(
                """INSERT INTO generation_groups
                   (folder_id, seq_in_folder, prompt_source, finalized_version_id, finalized_version_no, draft_id,
                    prompt_positive_snapshot, prompt_negative_snapshot, prompt_owner_finalized,
                    origin_type, source_image_id, source_generation_id, reuse_recorded_params, use_ref_image,
                    initiator_type, initiator_name, client_token, request_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(fid),
                    seq_in_folder,
                    prompt["source"],
                    prompt["version_id"],
                    prompt["version_no"],
                    prompt["draft_id"],
                    prompt["positive"],
                    prompt["negative"],
                    1 if prompt["owner_finalized"] else 0,
                    origin["origin_type"],
                    origin["source_image_id"],
                    origin["source_generation_id"],
                    1 if origin["reuse_recorded_params"] else 0,
                    1 if origin["use_ref_image"] else 0,
                    initiator_type,
                    initiator_name,
                    token,
                    json.dumps(request_json, ensure_ascii=False),
                    ts,
                ),
            )
            gid = int(cur.lastrowid)
            batch_ids: list[int] = []
            for it in items:
                model = it["model"]
                row = it["row"]
                snapshot = {
                    "key": model["key"],
                    "display_name": model["display_name"],
                    "backend_kind": model["backend_kind"],
                    "provider": images_svc.provider_info(
                        conn, {"provider_config_id": row.get("provider_config_id"), "provider": row.get("provider")}
                    )[0],
                    "model_name": model.get("model_name") or (model.get("backend_config") or {}).get("model"),
                    "capabilities": model.get("capabilities") or {},
                    "params_schema": model.get("params_schema") or {},
                    "default_params": model.get("default_params") or {},
                    "backend_config": model.get("backend_config") or {},
                    "secret_source": model.get("secret_source") or "file",
                    "provider_config_id": row.get("provider_config_id"),
                    "unit_price_cents": it["unit_price_cents"],
                    "price_source": it["price_source"],
                    "remote_model_id": row.get("remote_model_id"),
                    "secret_name": model.get("secret_name"),
                }
                ref_ids = [int(ref_image["upload_id"])] if (origin["use_ref_image"] and ref_image) else []
                est_amount = it["est_amount_cents"]
                est_cost_cny = round((est_amount or 0) / 100.0, 4)
                cur = conn.execute(
                    """INSERT INTO generations
                       (prompt_id, prompt_version_id, model_config_id, model_key, model_snapshot_json,
                        prompt_positive_snapshot, prompt_negative_snapshot, params_json, ref_upload_ids_json,
                        mode, requested_n, task_key, status, est_cost_cny, total_cost_cny, error_code, error_message,
                        client_token, retry_of_generation_id, created_at,
                        group_id, folder_id, prompt_source, finalized_version_id, finalized_version_no, draft_id,
                        origin_type, source_image_id, source_generation_id, reuse_recorded_params, use_ref_image,
                        initiator_type, initiator_name, api_params_json, unit_price_cents, price_source,
                        est_amount_cents, amount_cents)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        None,
                        None,
                        int(row["id"]),
                        it["model_key"],
                        json.dumps(snapshot, ensure_ascii=False),
                        prompt["positive"],
                        prompt["negative"],
                        json.dumps(it["merged"], ensure_ascii=False),
                        json.dumps(ref_ids),
                        it["mode"],
                        int(it["n_final"]),
                        "",
                        "queued",
                        est_cost_cny,
                        0.0,
                        None,
                        None,
                        None,
                        None,
                        ts,
                        gid,
                        int(fid),
                        prompt["source"],
                        prompt["version_id"],
                        prompt["version_no"],
                        prompt["draft_id"],
                        origin["origin_type"],
                        origin["source_image_id"],
                        origin["source_generation_id"],
                        1 if origin["reuse_recorded_params"] else 0,
                        1 if origin["use_ref_image"] else 0,
                        initiator_type,
                        initiator_name,
                        json.dumps(it["api_params"], ensure_ascii=False),
                        it["unit_price_cents"],
                        it["price_source"],
                        est_amount,
                        (0 if it["unit_price_cents"] is not None else None),
                    ),
                )
                bid = int(cur.lastrowid)
                conn.execute(
                    "UPDATE generations SET task_key=? WHERE id=?",
                    ("wb/f%d/g%d/b%d" % (int(fid), gid, bid), bid),
                )
                for idx in range(1, int(it["n_final"]) + 1):
                    conn.execute(
                        "INSERT INTO generation_items(generation_id, idx, status) VALUES (?,?,?)",
                        (bid, idx, "queued"),
                    )
                wb_usage_svc.insert_ledger_row(conn, bid)
                batch_ids.append(bid)
            projects_svc.save_default_selection(
                conn,
                int(fid),
                [{"model_key": it["model_key"], "n": int(it["n_final"])} for it in items],
                ts,
            )
            audit_event(
                conn,
                "generation_group",
                gid,
                "group.submit",
                {
                    "folder_id": int(fid),
                    "requested_n": sum(int(it["n_final"]) for it in items),
                    "n": len(items),
                    "status": "queued",
                    "actor": actor.name,
                    "actor_type": initiator_type,
                },
            )
    except sqlite3.IntegrityError as e:
        if "client_token" in str(e).lower() or "unique" in str(e).lower():
            existing = conn.execute("SELECT * FROM generation_groups WHERE client_token=?", (token,)).fetchone()
            if existing is not None:
                return 200, _submit_response(conn, settings, int(existing["id"]), duplicate=True)
        raise
    if queue is not None:
        try:
            queue.wake()
        except Exception:
            pass
    return 202, _submit_response(conn, settings, gid, duplicate=False)


def _submit_response(conn: sqlite3.Connection, settings: Settings, gid: int, *, duplicate: bool) -> dict[str, Any]:
    group = group_summary(conn, settings, gid)
    batches = conn.execute(
        "SELECT * FROM generations WHERE group_id=? ORDER BY id ASC", (int(gid),)
    ).fetchall()
    gens = []
    for b in batches:
        snap = _loads(b["model_snapshot_json"], {})
        ivals = conn.execute(
            "SELECT id, idx, status FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (int(b["id"]),)
        ).fetchall()
        gens.append(
            {
                "id": int(b["id"]),
                "model_key": b["model_key"],
                "model_display_name": str(snap.get("display_name") or b["model_key"]),
                "status": b["status"],
                "requested_n": int(b["requested_n"]),
                "items": [{"id": int(i["id"]), "idx": int(i["idx"]), "status": i["status"]} for i in ivals],
            }
        )
    return {"group": group, "generations": gens, "duplicate": bool(duplicate)}


# ================================================================ 序列化
def _group_row(conn: sqlite3.Connection, gid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM generation_groups WHERE id=?", (int(gid),)).fetchone()
    if row is None:
        raise not_found("生成组不存在", "group_not_found", {"group_id": int(gid)})
    return row


def _group_ledger_rows(conn: sqlite3.Connection, gid: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM usage_ledger WHERE group_id=? ORDER BY generation_id ASC, id ASC", (int(gid),)
    ).fetchall()


def _aggregate_group_status(ledger_rows: list[sqlite3.Row], gen_rows: list[sqlite3.Row]) -> str:
    statuses = [str(r["status"]) for r in ledger_rows]
    if not statuses and gen_rows:
        statuses = [str(r["status"]) for r in gen_rows]
    if not statuses:
        return "failed"
    if any(s in ("queued", "running") for s in statuses):
        return "running" if any(s == "running" for s in statuses) else "queued"
    if all(s == "succeeded" for s in statuses):
        return "succeeded"
    if any(s == "succeeded" for s in statuses):
        return "partial"
    if any(s == "uncertain" for s in statuses):
        return "uncertain"
    if all(s == "canceled" for s in statuses):
        return "canceled"
    return "failed"


def group_summary(conn: sqlite3.Connection, settings: Settings, gid: int) -> dict[str, Any]:
    g = _group_row(conn, gid)
    source = g["prompt_source"]
    label = ("v%d" % int(g["finalized_version_no"])) if (source == "finalized" and g["finalized_version_no"] is not None) else ("v" if source == "finalized" else "bot 草稿")
    led = _group_ledger_rows(conn, int(gid))
    gen_rows = conn.execute(
        "SELECT * FROM generations WHERE group_id=? ORDER BY id ASC", (int(gid),)
    ).fetchall()
    models: list[dict[str, Any]] = []
    for r in led:
        amount = r["amount_cents"]
        unit = r["unit_price_cents"]
        status = str(r["status"])
        models.append(
            {
                "model_key": r["model_key"],
                "display_name": r["model_display_snapshot"] or r["model_key"],
                "generation_id": int(r["generation_id"]),
                "requested_n": int(r["requested_n"]),
                "status": status,
                "amount_cents": int(amount) if amount is not None else None,
                "unit_price_cents": int(unit) if unit is not None else None,
                "unpriced": (amount is None and status not in ("failed", "canceled")),
            }
        )
    if not models:
        for r in gen_rows:
            snap = _loads(r["model_snapshot_json"], {})
            models.append(
                {
                    "model_key": r["model_key"],
                    "display_name": str(snap.get("display_name") or r["model_key"]),
                    "generation_id": int(r["id"]),
                    "requested_n": int(r["requested_n"]),
                    "status": r["status"],
                    "amount_cents": int(r["amount_cents"]) if r["amount_cents"] is not None else None,
                    "unit_price_cents": int(r["unit_price_cents"]) if r["unit_price_cents"] is not None else None,
                    "unpriced": r["unit_price_cents"] is None and r["status"] not in ("failed", "canceled"),
                }
            )
    requested_n = sum(int(r["requested_n"] or 0) for r in led) or sum(int(r["requested_n"] or 0) for r in gen_rows)
    succeeded_n = sum(int(r["succeeded_n"] or 0) for r in led) or sum(
        int(conn.execute("SELECT COUNT(*) AS c FROM generation_items WHERE generation_id=? AND status='succeeded'", (int(r["id"]),)).fetchone()["c"])
        for r in gen_rows
    )
    amount_total = sum(int(r["amount_cents"] or 0) for r in led) or sum(int(r["amount_cents"] or 0) for r in gen_rows)
    unpriced_count = sum(1 for m in models if m["unpriced"])
    uncertain_mark = any(bool(r["uncertain_mark"]) for r in led)
    status = _aggregate_group_status(led, gen_rows)
    if led:
        status = _aggregate_group_status(led, gen_rows)
    return {
        "id": int(g["id"]),
        "folder_id": int(g["folder_id"]),
        "seq_in_folder": int(g["seq_in_folder"]),
        "created_at": g["created_at"],
        "prompt": {
            "source": source,
            "version_no": g["finalized_version_no"],
            "version_id": g["finalized_version_id"],
            "label": label if label else ("v" if source == "finalized" else "bot 草稿"),
            "owner_finalized": bool(g["prompt_owner_finalized"]),
            "positive_preview": (g["prompt_positive_snapshot"] or "")[:120],
        },
        "origin": {
            "type": g["origin_type"],
            "source_image_id": g["source_image_id"],
            "source_generation_id": g["source_generation_id"],
        },
        "initiator": {"type": g["initiator_type"], "name": g["initiator_name"]},
        "models": models,
        "status": status,
        "requested_n": int(requested_n),
        "succeeded_n": int(succeeded_n),
        "amount_cents": int(amount_total),
        "unpriced_count": int(unpriced_count),
        "uncertain_mark": bool(uncertain_mark),
    }


def _batch_detail(
    conn: sqlite3.Connection, settings: Settings, gen_row: sqlite3.Row | dict, *, include_items: bool = True
) -> dict[str, Any]:
    gen = dict(gen_row)
    gid = int(gen["id"])
    item_rows = conn.execute(
        "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (gid,)
    ).fetchall()
    snap = _loads(gen.get("model_snapshot_json"), {})
    if not isinstance(snap, dict):
        snap = {}
    ledger = images_svc.ledger_row(conn, gid)
    price = images_svc._price_fields(ledger, gen)
    ap = images_svc.api_params_detail(conn, gen, snap)
    otype = gen.get("origin_type") or "first"
    source_n = gen.get("source_image_id")
    out: dict[str, Any] = {
        "id": gid,
        "group_id": int(gen["group_id"]) if gen.get("group_id") is not None else None,
        "folder_id": int(gen["folder_id"]) if gen.get("folder_id") is not None else None,
        "model_key": gen.get("model_key"),
        "model_display_name": str(snap.get("display_name") or gen.get("model_key") or ""),
        "status": gen.get("status"),
        "requested_n": int(gen.get("requested_n") or 0),
        "mode": gen.get("mode") or "t2i",
        "prompt_source": gen.get("prompt_source") or "library",
        "finalized_version_id": gen.get("finalized_version_id"),
        "version_no": gen.get("finalized_version_no"),
        "draft_id": gen.get("draft_id"),
        "prompt_owner_finalized": (gen.get("prompt_source") == "finalized"),
        "prompt_positive_snapshot": gen.get("prompt_positive_snapshot") or "",
        "prompt_negative_snapshot": gen.get("prompt_negative_snapshot") or "",
        "origin_type": otype,
        "source_image_id": int(source_n) if source_n is not None else None,
        "source_generation_id": (
            int(gen["source_generation_id"]) if gen.get("source_generation_id") is not None else None
        ),
        "reuse_recorded_params": bool(gen.get("reuse_recorded_params")),
        "use_ref_image": bool(gen.get("use_ref_image")),
        "initiator": {
            "type": gen.get("initiator_type") or "owner",
            "name": gen.get("initiator_name") or "主人",
        },
        "api_params": ap,
        "unit_price_cents": price["unit_price_cents"],
        "price_source": price["price_source"],
        "est_amount_cents": (int(gen["est_amount_cents"]) if gen.get("est_amount_cents") is not None else None),
        "amount_cents": price["amount_cents"],
        "uncertain_mark": price["uncertain_mark"],
        "error_code": gen.get("error_code"),
        "error_message": gen.get("error_message"),
        "created_at": gen.get("created_at"),
        "started_at": gen.get("started_at"),
        "finished_at": gen.get("finished_at"),
    }
    if include_items:
        out["items"] = [images_svc.image_card(conn, r) for r in item_rows]
    return out


# ================================================================ D6–D10
def list_groups(conn: sqlite3.Connection, settings: Settings, fid: int, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    try:
        limit = int(limit)
    except Exception:
        limit = 50
    try:
        offset = int(offset)
    except Exception:
        offset = 0
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    total = int(
        conn.execute("SELECT COUNT(*) AS c FROM generation_groups WHERE folder_id=?", (int(fid),)).fetchone()["c"]
    )
    rows = conn.execute(
        "SELECT id FROM generation_groups WHERE folder_id=? ORDER BY seq_in_folder DESC LIMIT ? OFFSET ?",
        (int(fid), limit, offset),
    ).fetchall()
    items = [group_summary(conn, settings, int(r["id"])) for r in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset, "has_more": offset + len(items) < total}


def get_group_detail(conn: sqlite3.Connection, settings: Settings, gid: int) -> dict[str, Any]:
    _group_row(conn, gid)
    group = group_summary(conn, settings, gid)
    gen_rows = conn.execute(
        "SELECT * FROM generations WHERE group_id=? ORDER BY id ASC", (int(gid),)
    ).fetchall()
    batches = []
    for g in gen_rows:
        ivals = conn.execute(
            "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (int(g["id"]),)
        ).fetchall()
        batches.append(
            {
                "generation": _batch_detail(conn, settings, g, include_items=False),
                "items": [images_svc.image_card(conn, i) for i in ivals],
            }
        )
    return {"group": group, "batches": batches}


def group_progress(conn: sqlite3.Connection, settings: Settings, gid: int) -> dict[str, Any]:
    _group_row(conn, gid)
    gen_rows = conn.execute(
        "SELECT * FROM generations WHERE group_id=? ORDER BY id ASC", (int(gid),)
    ).fetchall()
    batches = []
    all_terminal = True
    for g in gen_rows:
        ivals = conn.execute(
            "SELECT id, idx, status, error_code FROM generation_items WHERE generation_id=? ORDER BY idx ASC",
            (int(g["id"]),),
        ).fetchall()
        if g["status"] in ("queued", "running"):
            all_terminal = False
        items_out = []
        for i in ivals:
            if i["status"] in ("queued", "running"):
                all_terminal = False
            items_out.append(
                {"id": int(i["id"]), "idx": int(i["idx"]), "status": i["status"], "error_code": i["error_code"]}
            )
        batches.append(
            {
                "id": int(g["id"]),
                "model_key": g["model_key"],
                "status": g["status"],
                "items": items_out,
            }
        )
    led = _group_ledger_rows(conn, int(gid))
    status = _aggregate_group_status(led, gen_rows)
    finished = all_terminal and status not in ("queued", "running")
    return {"group_id": int(gid), "status": status, "finished": bool(finished), "batches": batches}


def get_batch_detail(conn: sqlite3.Connection, settings: Settings, gid: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if row is None:
        raise not_found("生成批次不存在", "generation_not_found", {"generation_id": int(gid)})
    return {"generation": _batch_detail(conn, settings, row, include_items=True)}


def list_batches(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    folder_id: int | None = None,
    group_id: int | None = None,
    model_key: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    where = ["1=1"]
    params: list[Any] = []
    if folder_id is not None:
        where.append("folder_id=?")
        params.append(int(folder_id))
    if group_id is not None:
        where.append("group_id=?")
        params.append(int(group_id))
    if model_key:
        where.append("model_key=?")
        params.append(str(model_key))
    if status:
        where.append("status=?")
        params.append(str(status))
    try:
        limit = int(limit)
    except Exception:
        limit = 50
    try:
        offset = int(offset)
    except Exception:
        offset = 0
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    where_sql = " AND ".join(where)
    total = int(conn.execute("SELECT COUNT(*) AS c FROM generations WHERE " + where_sql, params).fetchone()["c"])
    rows = conn.execute(
        "SELECT * FROM generations WHERE " + where_sql + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    items = [_batch_detail(conn, settings, r, include_items=True) for r in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset, "has_more": offset + len(items) < total}


def images_batch(conn: sqlite3.Connection, settings: Settings, ids: Any, actor=None) -> dict[str, Any]:
    return images_svc.images_batch(conn, settings, ids, actor)
