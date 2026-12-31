"""生成批次：估价、提交前拦截、幂等、取消、重试、恢复、状态汇总。"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from ..api.errors import ApiError, conflict, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..util import now_iso, today_str
from . import images as images_svc
from . import models as models_svc
from . import wb_usage as wb_usage_svc
from .audit import audit_event

PRIMARY_PROVIDER = "minimax"  # 仅用于可选付费后端的诊断兼容；不参与工作台限额与提交判断


def _loads(text: str | None, default: Any) -> Any:
    try:
        v = json.loads(text or "")
        return v
    except Exception:
        return default


def item_row_to_dict(r: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(r)
    return {
        "id": int(d["id"]),
        "generation_id": int(d["generation_id"]),
        "idx": int(d["idx"]),
        "status": d["status"],
        "not_before": d.get("not_before"),
        "spawn_count": int(d.get("spawn_count") or 0),
        "provider": d.get("provider"),
        "model": d.get("model"),
        "call_id": d.get("call_id"),
        "route_fallback": bool(d.get("route_fallback")),
        "cached": bool(d.get("cached")),
        "size": d.get("size"),
        "cost_cny": float(d.get("cost_cny") or 0),
        "output_rel_path": d.get("output_rel_path"),
        "output_url": (
            "/api/generation-items/%d/image" % int(d["id"]) if d.get("output_rel_path") else None
        ),
        "sha256": d.get("sha256"),
        "bytes": d.get("bytes"),
        "width": d.get("width"),
        "height": d.get("height"),
        "mime": d.get("mime"),
        "error_code": d.get("error_code"),
        "error_message": d.get("error_message"),
        "started_at": d.get("started_at"),
        "finished_at": d.get("finished_at"),
    }


def generation_row_to_dict(conn: sqlite3.Connection, g: sqlite3.Row, *, include_items: bool = True, include_snapshots: bool = False) -> dict[str, Any]:
    items = conn.execute(
        "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (int(g["id"]),)
    ).fetchall()
    out: dict[str, Any] = {
        "id": int(g["id"]),
        "prompt_id": int(g["prompt_id"]) if g["prompt_id"] is not None else None,
        "prompt_version_id": int(g["prompt_version_id"]) if g["prompt_version_id"] is not None else None,
        "model_config_id": int(g["model_config_id"]),
        "model_key": g["model_key"],
        "mode": g["mode"],
        "requested_n": int(g["requested_n"]),
        "task_key": g["task_key"],
        "status": g["status"],
        "est_cost_cny": g["est_cost_cny"],
        "total_cost_cny": float(g["total_cost_cny"] or 0),
        "error_code": g["error_code"],
        "error_message": g["error_message"],
        "client_token": g["client_token"],
        "retry_of_generation_id": g["retry_of_generation_id"],
        "created_at": g["created_at"],
        "started_at": g["started_at"],
        "finished_at": g["finished_at"],
        "params": _loads(g["params_json"], {}),
        "ref_upload_ids": _loads(g["ref_upload_ids_json"], []),
        "prompt_positive_snapshot": g["prompt_positive_snapshot"],
        "prompt_negative_snapshot": g["prompt_negative_snapshot"],
    }
    if include_items:
        out["items"] = [item_row_to_dict(i) for i in items]
    if include_snapshots:
        out["model_snapshot"] = _loads(g["model_snapshot_json"], {})
    return out


def get_generation(conn: sqlite3.Connection, gid: int) -> dict[str, Any]:
    g = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if not g:
        raise not_found("生成批次不存在", "generation_not_found")
    return generation_row_to_dict(conn, g, include_items=True, include_snapshots=True)


def list_generations(
    conn: sqlite3.Connection,
    *,
    prompt_id: int | None = None,
    version_id: int | None = None,
    model_key: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = ["1=1"]
    params: list[Any] = []
    if prompt_id is not None:
        where.append("prompt_id=?")
        params.append(int(prompt_id))
    if version_id is not None:
        where.append("prompt_version_id=?")
        params.append(int(version_id))
    if model_key:
        where.append("model_key=?")
        params.append(model_key)
    if status:
        where.append("status=?")
        params.append(status)
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    rows = conn.execute(
        "SELECT * FROM generations WHERE %s ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        % " AND ".join(where),
        params + [limit, offset],
    ).fetchall()
    return [generation_row_to_dict(conn, r) for r in rows]


# ---------------------------------------------------------------- 准备/估价


def _resolve_prompt_version(
    conn: sqlite3.Connection,
    *,
    prompt_id: int | None,
    version_id: int | None,
    positive: str | None,
    negative: str | None,
) -> dict[str, Any]:
    if version_id is not None:
        vrow = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (int(version_id),)).fetchone()
        if not vrow:
            raise not_found("版本不存在", "version_not_found")
        if prompt_id is not None and int(vrow["prompt_id"]) != int(prompt_id):
            raise ApiError(400, "version_parent_mismatch", "version_id 不属于该提示词")
        prow = conn.execute("SELECT * FROM prompts WHERE id=?", (int(vrow["prompt_id"]),)).fetchone()
        if not prow:
            raise not_found("提示词不存在", "prompt_not_found")
        return {
            "prompt_id": int(prow["id"]),
            "prompt_version_id": int(vrow["id"]),
            "version_no": int(vrow["version_no"]),
            "positive": vrow["positive"] or "",
            "negative": vrow["negative"] or "",
        }
    if prompt_id is not None:
        prow = conn.execute("SELECT * FROM prompts WHERE id=?", (int(prompt_id),)).fetchone()
        if not prow:
            raise not_found("提示词不存在", "prompt_not_found")
        if prow["head_version_id"] is None:
            raise unprocessable("validation_error", "该提示词没有版本")
        vrow = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (int(prow["head_version_id"]),)).fetchone()
        if not vrow:
            raise unprocessable("validation_error", "该提示词的头版本缺失")
        return {
            "prompt_id": int(prow["id"]),
            "prompt_version_id": int(vrow["id"]),
            "version_no": int(vrow["version_no"]),
            "positive": vrow["positive"] or "",
            "negative": vrow["negative"] or "",
        }
    if positive is None:
        raise unprocessable("validation_error", "需要 prompt_id / version_id 或 positive")
    if not isinstance(positive, str):
        raise unprocessable("validation_error", "positive 必须是字符串")
    return {
        "prompt_id": None,
        "prompt_version_id": None,
        "version_no": None,
        "positive": positive,
        "negative": negative or "",
    }


def _paid_bot(model: dict[str, Any]) -> str:
    return str((model.get("backend_config") or {}).get("paid_bot") or "bot-12")


def prepare_generation(
    conn: sqlite3.Connection,
    settings: Settings,
    paid,
    *,
    prompt_id: int | None = None,
    version_id: int | None = None,
    positive: str | None = None,
    negative: str | None = None,
    model_key: str | None = None,
    params: dict[str, Any] | None = None,
    n: int | None = None,
    mode: str | None = None,
    ref_upload_ids: list[int] | None = None,
    raw_passthrough: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw_params = params if isinstance(params, dict) else {}
    requested_mode = mode or raw_params.get("mode")
    if requested_mode is None and model_key:
        # 模型 default_params.mode 先参与能力解析（显式 model_key 时可预读；未传 mode 时不被误判为 t2i）
        mrow = conn.execute("SELECT * FROM model_configs WHERE key=?", (model_key,)).fetchone()
        if mrow is not None:
            probe_model = models_svc.parse_model_row_raw(mrow)
            default_mode = (probe_model.get("default_params") or {}).get("mode")
            if isinstance(default_mode, str) and default_mode:
                requested_mode = default_mode
    mode_hint = str(requested_mode or "t2i")
    capability = "edit" if mode_hint == "edit" else "t2i"
    # 未显式指定 model_key 时按能力指派 → 默认模型解析（生图 t2i / 改图 edit）
    model = models_svc.resolve_capability_model(
        conn,
        capability,
        explicit_key=model_key or None,
        secrets=settings.secrets,
        require_secret=True,
    )
    model_key = str(model["key"])
    if model["backend_kind"] == "paid_imagegen":
        prov = model.get("provider") or (model["backend_config"] or {}).get("provider") or "auto"
        if prov != "auto":
            raise conflict(
                "model_not_executable",
                "该模型为只读说明项（provider=%s），不可执行" % prov,
                {"model_key": model_key, "provider": prov},
            )

    pv = _resolve_prompt_version(conn, prompt_id=prompt_id, version_id=version_id, positive=positive, negative=negative)
    merged, n_final = models_svc.merge_and_validate_params(model, raw_params, n=n, raw_passthrough=raw_passthrough)
    if n_final > settings.max_n:
        raise unprocessable(
            "validation_error",
            "n 超过服务上限 %d" % settings.max_n,
            {"n": n_final, "max_n_per_generation": settings.max_n},
        )

    caps = model["capabilities"]
    if model["backend_kind"] not in models_svc.IMAGE_BACKEND_KINDS or not (
        (caps.get("modes") or [])
    ):
        raise unprocessable(
            "capability_mismatch",
            "模型『%s』不支持生图/改图能力" % models_svc.model_display(model),
            {"model_key": model_key, "capabilities": caps},
        )
    mode_final = str(mode or merged.get("mode") or requested_mode or "t2i")
    if mode_final not in ("t2i", "edit"):
        raise unprocessable("validation_error", "mode 只能是 t2i 或 edit")
    if mode_final not in (caps.get("modes") or []):
        raise unprocessable("mode_not_supported", "模型不支持模式 %s" % mode_final, {"modes": caps.get("modes")})
    merged["mode"] = mode_final

    ref_ids: list[int] = []
    for rid in ref_upload_ids or []:
        try:
            rid_int = int(rid)
        except Exception:
            raise unprocessable("validation_error", "ref_upload_ids 元素必须是整数")
        if rid_int not in ref_ids:
            ref_ids.append(rid_int)
    ref_rows: list[sqlite3.Row] = []
    ref_paths = []
    if ref_ids:
        for rid in ref_ids:
            row = images_svc.get_upload(conn, rid)
            ref_rows.append(row)
            ref_paths.append(images_svc.resolve_upload_path(settings, row))
    if mode_final == "edit":
        if not caps.get("supports_refs"):
            raise unprocessable("validation_error", "模型不支持参考图编辑")
        if not ref_ids:
            raise unprocessable("validation_error", "edit 模式至少需要 1 张参考图")
        max_refs = int(caps.get("max_refs") or 0)
        if max_refs and len(ref_ids) > max_refs:
            raise unprocessable("validation_error", "参考图最多 %d 张" % max_refs, {"max_refs": max_refs})
    else:
        if ref_ids:
            raise unprocessable("validation_error", "t2i 模式不应携带 ref_upload_ids")

    # ---- 估价（只用本地估价 / 可选付费后端 dry-run 估价；不读取其预算/白名单/硬停状态）----
    warnings: list[str] = []
    backend = model["backend_config"] or {}
    provider: str | None = None
    model_name: str | None = None
    size: str | None = merged.get("size")
    unit_cost = 0.0
    if model["backend_kind"] == "paid_imagegen":
        paid_bot = _paid_bot(model)
        try:
            dry = paid.estimate(
                paid_bot=paid_bot,
                positive=pv["positive"],
                size=str(merged.get("size") or "1.5K"),
                mode=mode_final,
                ref_paths=ref_paths,
            )
        except Exception as e:  # PaidError
            code = getattr(e, "code", "estimate_failed")
            exit_code = getattr(e, "exit_code", None)
            code_name = getattr(e, "code_name", "") or ""
            msg = getattr(e, "message", str(e))
            raise unprocessable(
                "model_param_invalid",
                "估价/参数校验失败：%s" % msg,
                {"exit_code": exit_code, "code_name": code_name, "reason": code},
            )
        unit_cost = round(float(dry.get("est_cost") or 0), 4)
        provider = dry.get("provider")
        model_name = dry.get("model")
        size = dry.get("size") or size
    elif model["backend_kind"] == "http_json":
        unit_cost = models_svc.http_json_unit_cost(model, merged)
        provider = str(backend.get("provider") or "http_json")
        model_name = str(backend.get("model") or model.get("model_name") or model_key)
    elif model["backend_kind"] == "comfyui":
        provider = "comfyui"
        model_name = str(model.get("model_name") or model_key)
    else:
        raise unprocessable("model_config_invalid", "未知后端类型")

    if not math.isfinite(unit_cost) or unit_cost < 0:
        unit_cost = 0.0
    unit_cost = round(unit_cost, 4)
    est_total = round(unit_cost * n_final, 4)

    return {
        "model": model,
        "model_key": model_key,
        "prompt_id": pv["prompt_id"],
        "prompt_version_id": pv["prompt_version_id"],
        "version_no": pv["version_no"],
        "positive": pv["positive"],
        "negative": pv["negative"],
        "params": merged,
        "n": n_final,
        "mode": mode_final,
        "ref_upload_ids": ref_ids,
        "ref_paths": ref_paths,
        "provider": provider,
        "model_name": model_name,
        "size": size,
        "unit_cost_cny": unit_cost,
        "est_total_cny": est_total,
        "warnings": warnings,
    }


def estimate_generation(conn: sqlite3.Connection, settings: Settings, paid, body: dict[str, Any]) -> dict[str, Any]:
    model_key = body.get("model_key")
    if model_key is not None and not isinstance(model_key, str):
        raise unprocessable("validation_error", "model_key 必须是字符串")
    prep = prepare_generation(
        conn,
        settings,
        paid,
        prompt_id=body.get("prompt_id"),
        version_id=body.get("version_id"),
        positive=body.get("positive"),
        negative=body.get("negative"),
        model_key=model_key,
        params=body.get("params") or {},
        n=body.get("n"),
        mode=body.get("mode"),
        ref_upload_ids=body.get("ref_upload_ids") or [],
        raw_passthrough=body.get("raw_passthrough"),
    )
    return {
        "provider": prep["provider"],
        "model": prep["model_name"],
        "size": prep["size"],
        "unit_cost_cny": prep["unit_cost_cny"],
        "n": prep["n"],
        "est_total_cny": prep["est_total_cny"],
        "est_cost": prep["est_total_cny"],
        "dry_run": prep["model"]["backend_kind"] == "paid_imagegen",
        "cached_possible": False,
        "warnings": prep["warnings"],
    }


def submit_generation(
    conn: sqlite3.Connection,
    settings: Settings,
    paid,
    queue,
    body: dict[str, Any],
    *,
    retry_of_generation_id: int | None = None,
) -> dict[str, Any]:
    client_token = body.get("client_token")
    if not isinstance(client_token, str) or not client_token.strip():
        raise unprocessable("validation_error", "client_token 必填（幂等键）")
    client_token = client_token.strip()[:200]
    existing = conn.execute("SELECT id, status FROM generations WHERE client_token=?", (client_token,)).fetchone()
    if existing:
        raise conflict(
            "duplicate_submit",
            "重复提交（client_token 已存在）",
            {"generation_id": int(existing["id"]), "status": existing["status"]},
        )
    prompt_id = body.get("prompt_id")
    if prompt_id is None:
        raise unprocessable("validation_error", "prompt_id 必填")
    model_key = body.get("model_key")
    if model_key is not None and not isinstance(model_key, str):
        raise unprocessable("validation_error", "model_key 必须是字符串")
    prep = prepare_generation(
        conn,
        settings,
        paid,
        prompt_id=prompt_id,
        version_id=body.get("version_id"),
        model_key=model_key,
        params=body.get("params") or {},
        n=body.get("n"),
        mode=body.get("mode"),
        ref_upload_ids=body.get("ref_upload_ids") or [],
        raw_passthrough=body.get("raw_passthrough"),
    )

    model = prep["model"]
    snapshot = {
        "key": model["key"],
        "display_name": model["display_name"],
        "backend_kind": model["backend_kind"],
        "provider": prep["provider"] or model.get("provider"),
        "model_name": prep["model_name"] or model.get("model_name"),
        "capabilities": model["capabilities"],
        "params_schema": model["params_schema"],
        "default_params": model["default_params"],
        "backend_config": model["backend_config"],
        "secret_source": model.get("secret_source") or "file",
    }
    if body.get("approval_id"):
        snapshot["_approval_id"] = str(body["approval_id"])

    ts = now_iso()
    try:
        with tx(conn):
            cur = conn.execute(
                """INSERT INTO generations
                   (prompt_id, prompt_version_id, model_config_id, model_key, model_snapshot_json,
                    prompt_positive_snapshot, prompt_negative_snapshot, params_json, ref_upload_ids_json,
                    mode, requested_n, task_key, status, est_cost_cny, total_cost_cny, client_token,
                    retry_of_generation_id, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(prep["prompt_id"]),
                    int(prep["prompt_version_id"]),
                    int(model["id"]),
                    prep["model_key"],
                    json.dumps(snapshot, ensure_ascii=False),
                    prep["positive"],
                    prep["negative"],
                    json.dumps(prep["params"], ensure_ascii=False),
                    json.dumps(prep["ref_upload_ids"]),
                    prep["mode"],
                    int(prep["n"]),
                    "",
                    "queued",
                    prep["est_total_cny"],
                    0.0,
                    client_token,
                    retry_of_generation_id,
                    ts,
                ),
            )
            gid = int(cur.lastrowid)
            task_key = "wb/%s/v%s/g%d" % (
                prep["prompt_id"],
                prep["version_no"] if prep["version_no"] is not None else 0,
                gid,
            )
            conn.execute("UPDATE generations SET task_key=? WHERE id=?", (task_key, gid))
            for idx in range(1, prep["n"] + 1):
                conn.execute(
                    "INSERT INTO generation_items(generation_id, idx, status) VALUES (?,?,?)",
                    (gid, idx, "queued"),
                )
            audit_event(
                conn,
                "generation",
                gid,
                "generation.submit",
                {
                    "generation_id": gid,
                    "prompt_id": int(prep["prompt_id"]),
                    "version_id": int(prep["prompt_version_id"]),
                    "model_key": prep["model_key"],
                    "n": int(prep["n"]),
                    "est_cost_cny": prep["est_total_cny"],
                },
            )
    except sqlite3.IntegrityError as e:
        if "client_token" in str(e).lower() or "unique" in str(e).lower():
            row = conn.execute("SELECT id, status FROM generations WHERE client_token=?", (client_token,)).fetchone()
            raise conflict(
                "duplicate_submit",
                "重复提交（client_token 已存在）",
                {"generation_id": int(row["id"]) if row else None, "status": row["status"] if row else None},
            )
        raise
    # 旧提示词库流程也纳入使用历史（§4.8 / D6）：批次创建后即补流水行（queued）；失败不静默吞错（F06）
    try:
        wb_usage_svc.ledger_ensure_row(conn, gid)
    except Exception as exc:  # noqa: BLE001
        wb_usage_svc.mark_reconcile_error(conn, gid, exc, source="submit", settings=settings)
    if queue is not None:
        try:
            queue.wake()
        except Exception:
            pass
    return {
        "generation_id": gid,
        "status": "queued",
        "task_key": task_key,
        "est_cost_cny": prep["est_total_cny"],
        "items": [{"idx": i, "status": "queued"} for i in range(1, prep["n"] + 1)],
    }


def retry_generation(
    conn: sqlite3.Connection,
    settings: Settings,
    paid,
    queue,
    gid: int,
    body: dict[str, Any],
) -> dict[str, Any]:
    old = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if not old:
        raise not_found("生成批次不存在", "generation_not_found")
    failed_only = bool(body.get("failed_only", True))
    items = conn.execute(
        "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx", (int(gid),)
    ).fetchall()
    failed = [i for i in items if i["status"] in ("failed", "uncertain")]
    if failed_only:
        if not failed:
            raise conflict("no_failed_items", "该批次没有失败/不确定项可重试")
        n = len(failed)
    else:
        n = int(old["requested_n"])
    if old["prompt_id"] is None or old["prompt_version_id"] is None:
        raise conflict(
            "retry_not_supported",
            "该批次不属于提示词库流程（由通用工作台提交），无法通过旧接口重试",
            {"generation_id": int(gid)},
        )
    params = _loads(old["params_json"], {})
    override = body.get("params_override")
    if override is not None:
        if not isinstance(override, dict):
            raise unprocessable("validation_error", "params_override 必须是对象")
        params.update(override)
    raw_rt = params.pop("raw_passthrough", None)
    payload = {
        "prompt_id": int(old["prompt_id"]),
        "version_id": int(old["prompt_version_id"]),
        "model_key": old["model_key"],
        "n": n,
        "params": params,
        "mode": old["mode"],
        "ref_upload_ids": _loads(old["ref_upload_ids_json"], []),
        "client_token": body.get("client_token"),
        "approval_id": body.get("approval_id"),
        "raw_passthrough": raw_rt,
    }
    return submit_generation(conn, settings, paid, queue, payload, retry_of_generation_id=int(gid))


def compute_generation_status(
    conn: sqlite3.Connection, gid: int, *, settings: Settings | None = None, source: str = "compute"
) -> str:
    g = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if not g:
        return ""
    items = conn.execute(
        "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx", (int(gid),)
    ).fetchall()
    statuses = [i["status"] for i in items]
    total_cost = round(sum(float(i["cost_cny"] or 0) for i in items), 4)
    if not statuses:
        new_status, finished_at, err_c, err_m = "failed", now_iso(), "E_INTERNAL", "批次没有 item"
    elif any(s in ("queued", "running") for s in statuses):
        new_status = "running" if (any(s == "running" for s in statuses) or g["started_at"]) else "queued"
        finished_at, err_c, err_m = None, None, None
    else:
        finished_at = g["finished_at"] or now_iso()
        err_c, err_m = None, None
        first_err = next((i for i in items if i["error_code"]), None)
        if first_err:
            err_c, err_m = first_err["error_code"], first_err["error_message"]
        if all(s == "succeeded" for s in statuses):
            new_status = "succeeded"
            err_c, err_m = None, None
        elif all(s == "canceled" for s in statuses):
            new_status = "canceled"
            err_c, err_m = None, None
        elif any(s == "succeeded" for s in statuses):
            new_status = "partial"
        else:
            failed_items = [i for i in items if i["status"] == "failed"]
            uncertain_items = [i for i in items if i["status"] == "uncertain"]
            if (
                failed_items
                and not uncertain_items
                and all(i["error_code"] == "E_KILLED" for i in failed_items)
                and all(s in ("failed", "canceled") for s in statuses)
            ):
                new_status = "blocked"
            else:
                new_status = "failed"
    conn.execute(
        "UPDATE generations SET status=?, total_cost_cny=?, error_code=?, error_message=?, finished_at=? WHERE id=?",
        (new_status, total_cost, err_c, err_m, finished_at, int(gid)),
    )
    # 使用流水钩子：同事务同步状态/张数/金额（无行则补插）；失败落 reconcile_error+审计+ERROR 日志（F06）
    wb_usage_svc.safe_ledger_sync(conn, int(gid), source="%s:%s" % (source, new_status), settings=settings)
    return new_status


def finalize_generation(
    conn: sqlite3.Connection, gid: int, *, settings: Settings | None = None, source: str = "finalize"
) -> str:
    with tx(conn):
        return compute_generation_status(conn, gid, settings=settings, source=source)


def cancel_generation(
    conn: sqlite3.Connection, gid: int, *, settings: Settings | None = None
) -> dict[str, Any]:
    g = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if not g:
        raise not_found("生成批次不存在", "generation_not_found")
    ts = now_iso()
    with tx(conn):
        queued = conn.execute(
            "SELECT id FROM generation_items WHERE generation_id=? AND status='queued'", (int(gid),)
        ).fetchall()
        for q in queued:
            conn.execute(
                "UPDATE generation_items SET status='canceled', not_before=NULL, finished_at=? WHERE id=?",
                (ts, int(q["id"])),
            )
        audit_event(
            conn,
            "generation",
            gid,
            "generation.cancel",
            {"generation_id": int(gid), "item_ids": [int(q["id"]) for q in queued]},
        )
        status = compute_generation_status(conn, gid, settings=settings, source="cancel")
    running = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM generation_items WHERE generation_id=? AND status='running'", (int(gid),)
        ).fetchone()["c"]
    )
    return {
        "generation_id": int(gid),
        "status": status,
        "canceled_items": len(queued),
        "running_items": running,
        "note": "正在执行的 item 不可中断，结束后按实际结果落终态" if running else "",
    }


def recover_running_generations(conn: sqlite3.Connection, *, settings: Settings | None = None) -> int:
    """启动恢复：running item → uncertain（E_RESTART），不自动重提；重算相关批次状态。"""
    rows = conn.execute("SELECT * FROM generation_items WHERE status='running'").fetchall()
    ts = now_iso()
    recovered = 0
    if rows:
        gids = sorted({int(r["generation_id"]) for r in rows})
        with tx(conn):
            for r in rows:
                conn.execute(
                    "UPDATE generation_items SET status='uncertain', error_code='E_RESTART', error_message=?, finished_at=? WHERE id=?",
                    ("进程重启前已提交，可能已计费，请到账本核对", ts, int(r["id"])),
                )
                audit_event(
                    conn,
                    "generation_item",
                    r["id"],
                    "item.restart_recovered",
                    {"generation_id": int(r["generation_id"]), "item_id": int(r["id"]), "status": "uncertain"},
                )
                recovered += 1
        for gid in gids:
            finalize_generation(conn, gid, settings=settings, source="recover")
    # 其他非终态批次（例如 queued 批次仍有 queued item）保持不变；running 但无 running item 的批次重算
    for g in conn.execute("SELECT id FROM generations WHERE status='running'").fetchall():
        finalize_generation(conn, int(g["id"]), settings=settings, source="recover")
    return recovered
