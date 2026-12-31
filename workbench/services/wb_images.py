"""图片卡/详情序列化、全部图片筛选、actions_allowed、直达 URL（item 472 §4.0.1 / §4.5）。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..api.actor import Actor, can_bot_finalize
from ..api.errors import ApiError, not_found, unprocessable
from ..config import Settings
from ..util import safe_join_inside
from . import wb_annotations as anno_svc
from . import wb_projects as projects_svc

FIXED_PARAM_ITEMS = (
    ("size", "尺寸"),
    ("n", "张数"),
    ("seed", "随机种子"),
    ("negative_prompt", "负向词"),
    ("ref_image", "参考图来源"),
)
TAG_VALUES = ("good", "finalized", "pending_owner", "seen", "returned", "unclassified")
PROVIDER_LABELS = {
    "volcengine": "火山方舟",
    "minimax": "MiniMax",
    "openai_compat": "OpenAI 兼容",
    "auto": "可选付费后端",
    "http_json": "HTTP JSON",
    "comfyui": "ComfyUI",
}


def _loads(text: Any, default: Any) -> Any:
    try:
        return json.loads(text or "")
    except Exception:
        return default


def get_item_row(conn: sqlite3.Connection, iid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(iid),)).fetchone()
    if row is None:
        raise not_found("图片不存在或已删除", "image_not_found", {"image_id": int(iid)})
    return row


def get_generation_row(conn: sqlite3.Connection, gid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if row is None:
        raise not_found("生成批次不存在", "generation_not_found", {"generation_id": int(gid)})
    return row


def ledger_row(conn: sqlite3.Connection, generation_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM usage_ledger WHERE generation_id=?", (int(generation_id),)
    ).fetchone()


# ---------------------------------------------------------------- 上下文
def item_context(conn: sqlite3.Connection, item: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(item)
    gen = conn.execute("SELECT * FROM generations WHERE id=?", (int(d["generation_id"]),)).fetchone()
    if gen is None:
        raise not_found("生成批次不存在", "generation_not_found", {"generation_id": int(d["generation_id"])})
    folder_row, project_row = (None, None)
    if gen["folder_id"] is not None:
        folder_row, project_row = projects_svc.folder_is_active(conn, int(gen["folder_id"]))
    group_row = None
    if gen["group_id"] is not None:
        group_row = conn.execute(
            "SELECT * FROM generation_groups WHERE id=?", (int(gen["group_id"]),)
        ).fetchone()
    return {
        "item": d,
        "gen": dict(gen),
        "folder": dict(folder_row) if folder_row is not None else None,
        "project": dict(project_row) if project_row is not None else None,
        "group": dict(group_row) if group_row is not None else None,
        "ledger": ledger_row(conn, int(gen["id"])),
        "snapshot": _model_snapshot(conn, gen),
    }


def _model_snapshot(conn: sqlite3.Connection, gen: sqlite3.Row | dict) -> dict[str, Any]:
    snap = _loads(dict(gen).get("model_snapshot_json"), {})
    if not isinstance(snap, dict):
        snap = {}
    snap = dict(snap)
    if snap.get("display_name") is None or snap.get("params_schema") is None:
        mrow = conn.execute(
            "SELECT * FROM model_configs WHERE id=?", (int(gen["model_config_id"]),)
        ).fetchone()
        if mrow is not None:
            snap.setdefault("key", mrow["key"])
            snap.setdefault("display_name", mrow["display_name"])
            snap.setdefault("backend_kind", mrow["backend_kind"])
            snap.setdefault("provider", mrow["provider"])
            snap.setdefault("model_name", mrow["model_name"])
            if not snap.get("params_schema"):
                snap["params_schema"] = _loads(mrow["params_schema_json"], {}) or {}
            if not snap.get("capabilities"):
                snap["capabilities"] = _loads(mrow["capabilities_json"], {}) or {}
            if not snap.get("backend_config"):
                snap["backend_config"] = _loads(mrow["backend_config_json"], {}) or {}
    return snap


def provider_info(conn: sqlite3.Connection, snapshot: dict[str, Any]) -> tuple[str, str]:
    """返回 (provider_id_or_raw, provider_label)。"""
    pid = snapshot.get("provider_config_id")
    if pid is not None:
        prow = conn.execute("SELECT * FROM provider_configs WHERE id=?", (int(pid),)).fetchone()
        if prow is not None:
            tpl = str(prow["template"])
            return tpl, PROVIDER_LABELS.get(tpl, tpl)
    raw = str(snapshot.get("provider") or "").strip()
    if raw in PROVIDER_LABELS:
        return raw, PROVIDER_LABELS[raw]
    if raw:
        return raw, raw
    return "http_json", PROVIDER_LABELS["http_json"]


def prompt_info(conn: sqlite3.Connection, gen: sqlite3.Row | dict) -> dict[str, Any]:
    g = dict(gen)
    source = g.get("prompt_source") or "library"
    version_no = g.get("finalized_version_no")
    version_id = g.get("finalized_version_id")
    draft_id = g.get("draft_id")
    label = ""
    if source == "finalized":
        label = "v%s" % version_no if version_no is not None else ""
        if version_no is None and version_id is not None:
            vrow = conn.execute(
                "SELECT version_no FROM folder_finalized_versions WHERE id=?", (int(version_id),)
            ).fetchone()
            if vrow is not None:
                version_no = int(vrow["version_no"])
                label = "v%d" % version_no
    elif source == "bot_draft":
        label = "bot 草稿"
    else:
        pvid = g.get("prompt_version_id")
        if pvid is not None:
            vrow = conn.execute("SELECT version_no FROM prompt_versions WHERE id=?", (int(pvid),)).fetchone()
            if vrow is not None:
                version_no = int(vrow["version_no"])
                label = "v%d" % version_no
        else:
            label = "提示词库"
    owner_finalized = source == "finalized"
    return {
        "source": source,
        "version_no": version_no,
        "version_id": version_id,
        "label": label,
        "owner_finalized": owner_finalized,
        "positive": g.get("prompt_positive_snapshot") or "",
        "negative": g.get("prompt_negative_snapshot") or "",
        "draft_id": draft_id,
    }


def _price_fields(ledger: sqlite3.Row | dict | None, gen: sqlite3.Row | dict) -> dict[str, Any]:
    g = dict(gen)
    if ledger is not None:
        l = dict(ledger)
        unit = l.get("unit_price_cents")
        amount = l.get("amount_cents")
        price_source = g.get("price_source")
        uncertain_mark = bool(l.get("uncertain_mark"))
    else:
        unit = g.get("unit_price_cents")
        amount = g.get("amount_cents")
        price_source = g.get("price_source")
        uncertain_mark = False
    return {
        "unit_price_cents": int(unit) if unit is not None else None,
        "amount_cents": int(amount) if amount is not None else None,
        "price_source": price_source,
        "uncertain_mark": uncertain_mark,
    }


def amount_kind(status: str, amount_cents: int | None) -> str:
    if amount_cents is None:
        if status in ("failed", "canceled", "blocked"):
            return "failed_zero"
        return "unpriced"
    if amount_cents == 0 and status in ("failed", "canceled", "blocked"):
        return "failed_zero"
    return "priced"


def _active_project_folder(ctx: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    folder = ctx.get("folder")
    project = ctx.get("project")
    if folder is None or project is None:
        return None, None
    return {"id": int(project["id"]), "name": project["name"]}, {"id": int(folder["id"]), "name": folder["name"]}


def image_card_from_context(conn: sqlite3.Connection, ctx: dict[str, Any], actor: Actor | None = None) -> dict[str, Any]:
    item = ctx["item"]
    gen = ctx["gen"]
    snap = ctx["snapshot"]
    led = ctx["ledger"]
    project, folder = _active_project_folder(ctx)
    price = _price_fields(led, gen)
    status = item["status"]
    iid = int(item["id"])
    direct = projects_svc.image_direct_url(
        project["id"] if project else None, folder["id"] if folder else None, iid
    )
    ann_count = int(
        conn.execute("SELECT COUNT(*) AS c FROM annotations WHERE image_id=?", (iid,)).fetchone()["c"]
    )
    display_name = str(snap.get("display_name") or gen.get("model_key") or "")
    generated_at = item.get("finished_at") or gen.get("created_at")
    p_info = prompt_info(conn, gen)
    return {
        "id": iid,
        "status": status,
        "image_url": "/api/wb/images/%d/file" % iid,
        "width": item.get("width"),
        "height": item.get("height"),
        "mime": item.get("mime"),
        "model_key": gen.get("model_key"),
        "model_display_name": display_name,
        "prompt_version_label": p_info["label"],
        "prompt_owner_finalized": p_info["owner_finalized"],
        "prompt_source": p_info["source"],
        "generation_id": int(gen["id"]),
        "group_id": int(gen["group_id"]) if gen.get("group_id") is not None else None,
        "group_seq": int(ctx["group"]["seq_in_folder"]) if ctx.get("group") else None,
        "idx": int(item["idx"]),
        "project": project,
        "folder": folder,
        "initiator": {
            "type": gen.get("initiator_type") or "owner",
            "name": gen.get("initiator_name") or "主人",
        },
        "good": {
            "marked": bool(item.get("is_good")),
            "note": item.get("good_note") or "",
            "by": item.get("good_marked_by"),
            "at": item.get("good_marked_at"),
        },
        "review": {
            "state": item.get("review_state") or "none",
            "note": item.get("review_note") or "",
            "return_note": item.get("review_return_note") or "",
            "requested_by": item.get("review_requested_by"),
            "requested_at": item.get("review_requested_at"),
            "decided_by": item.get("review_decided_by"),
            "decided_at": item.get("review_decided_at"),
        },
        "finalized": (
            {
                "at": item.get("finalized_at"),
                "by": item.get("finalized_by"),
                "by_type": item.get("finalized_by_type"),
            }
            if item.get("finalized_at") is not None
            else None
        ),
        "annotation_count": ann_count,
        "unit_price_cents": price["unit_price_cents"],
        "amount_cents": price["amount_cents"],
        "amount_kind": amount_kind(status, price["amount_cents"]),
        "generated_at": generated_at,
        "direct_url": direct,
    }


def image_card(conn: sqlite3.Connection, item: sqlite3.Row | dict, actor: Actor | None = None) -> dict[str, Any]:
    return image_card_from_context(conn, item_context(conn, item), actor)


# ---------------------------------------------------------------- 详情
def api_params_detail(conn: sqlite3.Connection, gen: sqlite3.Row | dict, snapshot: dict[str, Any]) -> dict[str, Any]:
    g = dict(gen)
    raw = _loads(g.get("api_params_json"), {})
    if isinstance(raw, dict) and raw:
        recorded = raw.get("recorded") if isinstance(raw.get("recorded"), dict) else {}
        not_applicable = raw.get("not_applicable") if isinstance(raw.get("not_applicable"), list) else []
        reused_from = raw.get("reused_from_generation_id")
        ref_image = raw.get("ref_image")
    else:
        recorded = _legacy_recorded(g, snapshot)
        not_applicable = []
        reused_from = None
        ref_image = None
    schema_params = ((snapshot.get("params_schema") or {}).get("params") or []) if isinstance(snapshot.get("params_schema"), dict) else []
    schema_labels = {str(p.get("key")): str(p.get("label") or p.get("key")) for p in schema_params if isinstance(p, dict)}
    schema_keys = [str(p.get("key")) for p in schema_params if isinstance(p, dict) and p.get("key")]

    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    def _item(key: str, label: str) -> dict[str, Any]:
        if key == "ref_image":
            rec = ref_image is not None
            val = ref_image if rec else None
        else:
            rec = key in recorded
            val = recorded.get(key) if rec else None
        it: dict[str, Any] = {"key": key, "label": label, "value": val, "recorded": rec}
        if not rec:
            it["display"] = "未记录"
        if key == "n" and rec:
            it["note"] = "队列按张逐一调用（每次 n=1）"
        return it

    for key, label in FIXED_PARAM_ITEMS:
        items.append(_item(key, label))
        seen_keys.add(key)
    for key in schema_keys:
        if key in seen_keys:
            continue
        items.append(_item(key, schema_labels.get(key, key)))
        seen_keys.add(key)
    for key in recorded.keys():
        if key in seen_keys:
            continue
        items.append(_item(key, key))
        seen_keys.add(key)
    not_recorded = [it["key"] for it in items if not it["recorded"]]
    gid = g.get("id")
    led = ledger_row(conn, int(gid)) if gid is not None else None
    return {
        "recorded": recorded,
        "items": items,
        "not_recorded": not_recorded,
        "not_applicable": not_applicable,
        "reused_from_generation_id": reused_from,
        "ref_image": ref_image,
        # F07：前端详情页从 batch.api_params.amount_formula 读取金额公式（与 batch.amount_formula 同值）
        "amount_formula": amount_formula(led, g),
    }


def _legacy_recorded(gen: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    params = _loads(gen.get("params_json"), {})
    if not isinstance(params, dict):
        params = {}
    out: dict[str, Any] = {}
    for k, v in params.items():
        if k in ("raw_passthrough", "n", "mode"):
            continue
        out[k] = v
    out["n"] = int(gen.get("requested_n") or 1)
    out["mode"] = gen.get("mode") or "t2i"
    model_name = snapshot.get("model_name") or gen.get("model_key")
    if model_name:
        out["model"] = model_name
    return out


def origin_detail(conn: sqlite3.Connection, gen: sqlite3.Row | dict) -> dict[str, Any]:
    g = dict(gen)
    otype = g.get("origin_type") or "first"
    sid = g.get("source_image_id")
    source_image_url = None
    source_direct_url = None
    if sid is not None:
        srow = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(sid),)).fetchone()
        if srow is not None:
            source_image_url = "/api/wb/images/%d/file" % int(sid)
            sgen = conn.execute("SELECT * FROM generations WHERE id=?", (int(srow["generation_id"]),)).fetchone()
            if sgen is not None and sgen["folder_id"] is not None:
                frow, prow = projects_svc.folder_is_active(conn, int(sgen["folder_id"]))
                if frow is not None and prow is not None:
                    source_direct_url = projects_svc.image_direct_url(
                        int(prow["id"]), int(frow["id"]), int(sid)
                    )
            if source_direct_url is None:
                source_direct_url = "/i/%d" % int(sid)
    return {
        "type": otype,
        "source_image_id": int(sid) if sid is not None else None,
        "source_image_url": source_image_url,
        "source_direct_url": source_direct_url,
        "source_generation_id": (
            int(g["source_generation_id"]) if g.get("source_generation_id") is not None else None
        ),
        "reuse_recorded_params": bool(g.get("reuse_recorded_params")),
        "use_ref_image": bool(g.get("use_ref_image")),
    }


def amount_formula(ledger: sqlite3.Row | dict | None, gen: sqlite3.Row | dict) -> str:
    price = _price_fields(ledger, gen)
    g = dict(gen)
    if ledger is not None:
        l = dict(ledger)
        status = l.get("status") or g.get("status")
        succ = int(l.get("succeeded_n") or 0)
        unc = int(l.get("uncertain_n") or 0)
    else:
        status = g.get("status")
        items = g.get("_items")
        succ = int(sum(1 for i in items if i["status"] == "succeeded")) if isinstance(items, list) else 0
        unc = int(sum(1 for i in items if i["status"] == "uncertain")) if isinstance(items, list) else 0
    unit = price["unit_price_cents"]
    amount = price["amount_cents"]
    if unit is None:
        if status in ("failed", "canceled", "blocked"):
            return "无单价记录；失败/取消，金额 ¥0.00"
        if status in ("queued", "running"):
            return "无单价记录；生成中"
        return "无单价记录，不计入金额"
    if status in ("failed", "canceled", "blocked"):
        return "失败或取消：不计费（成功 0 张 = ¥0.00）"
    if status in ("queued", "running"):
        return "单价 ¥%.2f × 请求 %d 张（生成中）" % (unit / 100.0, int(g.get("requested_n") or 0))
    if unc > 0 and succ > 0:
        base = "单价 ¥%.2f × (成功 %d 张 + 不确定 %d 张) = ¥%.2f（含不确定项，按预估待核对）" % (
            unit / 100.0, succ, unc, (amount or 0) / 100.0
        )
    elif unc > 0:
        base = "单价 ¥%.2f × 不确定 %d 张 = ¥%.2f（按预估待核对）" % (
            unit / 100.0, unc, (amount or 0) / 100.0
        )
    else:
        base = "单价 ¥%.2f × 成功 %d 张 = ¥%.2f" % (unit / 100.0, succ, (amount or 0) / 100.0)
        req = int(g.get("requested_n") or 0)
        if status == "partial" or (req and req > succ and succ > 0):
            failed_n = max(0, req - succ - unc)
            if failed_n:
                base += "（另有 %d 张未成功，不计费）" % failed_n
    return base


def actions_allowed_for(conn: sqlite3.Connection, item: sqlite3.Row | dict, actor: Actor | None) -> dict[str, Any]:
    status = item["status"]
    if status != "succeeded":
        return {
            "good": False,
            "annotate": False,
            "finalize": False,
            "review_request": False,
            "regenerate": False,
            "disabled_reason": "仅成功生成的图片可标记/批注/定稿",
        }
    if actor is None or actor.kind == "owner":
        return {
            "good": True,
            "annotate": True,
            "finalize": True,
            # F2/F3（请主人看/撤销）仅 Orca bot 可调，主人调用会 403 bot_identity_required
            "review_request": False,
            "regenerate": True,
            "disabled_reason": None,
        }
    return {
        "good": True,
        "annotate": False,
        "finalize": can_bot_finalize(conn, actor.name),
        "review_request": True,
        "regenerate": True,
        "disabled_reason": None,
    }


def image_detail(conn: sqlite3.Connection, settings: Settings, iid: int, actor: Actor | None = None) -> dict[str, Any]:
    item = get_item_row(conn, iid)
    ctx = item_context(conn, item)
    card = image_card_from_context(conn, ctx, actor)
    gen = ctx["gen"]
    snap = ctx["snapshot"]
    item_d = ctx["item"]
    led = ctx["ledger"]
    gen["_items"] = conn.execute(
        "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (int(gen["id"]),)
    ).fetchall()
    project, folder = _active_project_folder(ctx)
    provider_id, provider_name = provider_info(conn, snap)
    mrow = conn.execute("SELECT * FROM model_configs WHERE id=?", (int(gen["model_config_id"]),)).fetchone()
    model_meta = {
        "key": gen.get("model_key"),
        "display_name": card["model_display_name"],
        "model_name": snap.get("model_name") or (mrow["model_name"] if mrow is not None else None),
        "provider": provider_id,
        "provider_name": provider_name,
        "backend_kind": snap.get("backend_kind") or (mrow["backend_kind"] if mrow is not None else None),
        "enabled": bool(mrow["enabled"]) if mrow is not None else False,
    }
    price = _price_fields(led, gen)
    p_info = prompt_info(conn, gen)
    review_refs = conn.execute(
        """SELECT rri.review_request_id AS review_request_id, rr.message_id AS message_id
           FROM review_request_items rri JOIN review_requests rr ON rr.id = rri.review_request_id
           WHERE rri.image_id=? ORDER BY rri.review_request_id ASC""",
        (int(iid),),
    ).fetchall()
    detail = dict(card)
    detail.update(
        {
            "prompt": {
                "source": p_info["source"],
                "version_no": p_info["version_no"],
                "version_id": p_info["version_id"],
                "label": p_info["label"],
                "owner_finalized": p_info["owner_finalized"],
                "positive": p_info["positive"],
                "negative": p_info["negative"],
                "draft_id": p_info["draft_id"],
            },
            "model": model_meta,
            "group": (
                {"id": int(ctx["group"]["id"]), "seq_in_folder": int(ctx["group"]["seq_in_folder"])}
                if ctx.get("group")
                else None
            ),
            "batch": {
                "id": int(gen["id"]),
                "requested_n": int(gen.get("requested_n") or 0),
                "idx": int(item_d["idx"]),
                "mode": gen.get("mode") or "t2i",
                "status": gen.get("status"),
                "error_code": gen.get("error_code"),
                "error_message": gen.get("error_message"),
                "unit_price_cents": price["unit_price_cents"],
                "price_source": price["price_source"],
                "amount_cents": price["amount_cents"],
                "uncertain_mark": price["uncertain_mark"],
                "amount_formula": amount_formula(led, gen),
            },
            "api_params": api_params_detail(conn, gen, snap),
            "origin": origin_detail(conn, gen),
            "annotations": anno_svc.annotations_for_image(conn, int(iid)),
            "review_request_refs": [
                {"review_request_id": int(r["review_request_id"]), "message_id": int(r["message_id"])}
                for r in review_refs
            ],
            "actions_allowed": actions_allowed_for(conn, item_d, actor),
            "file": {
                "rel_path_set": bool(item_d.get("output_rel_path")),
                "sha256": item_d.get("sha256"),
                "bytes": item_d.get("bytes"),
            },
        }
    )
    return detail


def get_image_detail(
    conn: sqlite3.Connection, settings: Settings, iid: int, actor: Actor | None = None
) -> dict[str, Any]:
    return {"image": image_detail(conn, settings, int(iid), actor)}


def image_file_response(conn: sqlite3.Connection, settings: Settings, iid: int):
    from fastapi.responses import FileResponse

    item = get_item_row(conn, iid)
    if not item["output_rel_path"]:
        raise not_found("产物不存在", "output_not_found", {"image_id": int(iid)})
    try:
        path = safe_join_inside(settings.home, str(item["output_rel_path"]))
    except ValueError:
        raise ApiError(400, "invalid_path", "产物路径越界")
    if not path.is_file():
        raise not_found("产物文件已丢失", "output_not_found", {"image_id": int(iid)})
    return FileResponse(
        str(path),
        media_type=str(item["mime"] or "application/octet-stream"),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


# ---------------------------------------------------------------- E1 全部图片
def _parse_tags(tag: str | None) -> list[str]:
    if tag is None or not str(tag).strip():
        return []
    raw = [t.strip() for t in str(tag).split(",") if t.strip()]
    bad = [t for t in raw if t not in TAG_VALUES]
    if bad:
        raise unprocessable(
            "validation_error",
            "tag 非法：%s" % ", ".join(bad),
            {"allowed": list(TAG_VALUES), "invalid": bad},
        )
    out: list[str] = []
    for t in raw:
        if t not in out:
            out.append(t)
    return out


_UNCLASSIFIED_SQL = (
    "(g.folder_id IS NULL OR NOT EXISTS ("
    " SELECT 1 FROM folders f JOIN projects p ON p.id = f.project_id"
    " WHERE f.id = g.folder_id AND f.deleted_at IS NULL AND p.deleted_at IS NULL))"
)


def _base_filters(conn: sqlite3.Connection, query: dict[str, Any], *, include_tag: bool = True, include_q: bool = True) -> tuple[list[str], list[Any], list[int] | None]:
    where: list[str] = ["1=1"]
    params: list[Any] = []
    project = query.get("project")
    if project is not None:
        where.append(
            "EXISTS (SELECT 1 FROM folders f JOIN projects p ON p.id=f.project_id"
            " WHERE f.id=g.folder_id AND f.project_id=? AND f.deleted_at IS NULL AND p.deleted_at IS NULL)"
        )
        params.append(int(project))
    folder = query.get("folder")
    if folder is not None:
        where.append("g.folder_id=?")
        params.append(int(folder))
    model = query.get("model")
    if model:
        where.append("g.model_key=?")
        params.append(str(model))
    by = query.get("by")
    if by:
        where.append("g.initiator_name=?")
        params.append(str(by))
    status = query.get("status")
    if status:
        where.append("i.status=?")
        params.append(str(status))
    group = query.get("group")
    if group is not None:
        where.append("g.group_id=?")
        params.append(int(group))
    date_from = query.get("from")
    if date_from:
        # 与使用历史 ledger_date（= created_at[:10]，北京时间提交日）同口径
        where.append("substr(g.created_at, 1, 10) >= ?")
        params.append(str(date_from)[:10])
    date_to = query.get("to")
    if date_to:
        where.append("substr(g.created_at, 1, 10) <= ?")
        params.append(str(date_to)[:10])
    matched_ids: list[int] | None = None
    if include_q and query.get("q"):
        from . import wb_search as search_svc

        matched_ids = list(search_svc.match_image_ids(conn, str(query.get("q"))).keys())
    if include_tag:
        tags = _parse_tags(query.get("tag"))
        for t in tags:
            if t == "good":
                where.append("i.is_good=1")
            elif t == "finalized":
                where.append("i.finalized_at IS NOT NULL")
            elif t == "pending_owner":
                where.append("i.review_state='pending_owner'")
            elif t == "seen":
                where.append("i.review_state='seen'")
            elif t == "returned":
                where.append("i.review_state='returned'")
            elif t == "unclassified":
                where.append(_UNCLASSIFIED_SQL)
    return where, params, matched_ids


def _filters_for(conn: sqlite3.Connection, query: dict[str, Any], *, include_tag: bool = True, include_q: bool = True) -> tuple[str, list[Any]]:
    where, params, matched_ids = _base_filters(conn, query, include_tag=include_tag, include_q=include_q)
    if matched_ids is not None:
        if matched_ids:
            where.append("i.id IN (%s)" % ",".join("?" for _ in matched_ids))
            params.extend(matched_ids)
        else:
            where.append("0=1")
    return " AND ".join(where), params


_FROM_SQL = (
    " FROM generation_items i JOIN generations g ON g.id = i.generation_id "
    "LEFT JOIN generation_groups gg ON gg.id = g.group_id "
)

_FACET_SQL = (
    "SELECT COUNT(*) AS total,"
    " COALESCE(SUM(CASE WHEN i.is_good=1 THEN 1 ELSE 0 END),0) AS good,"
    " COALESCE(SUM(CASE WHEN i.finalized_at IS NOT NULL THEN 1 ELSE 0 END),0) AS finalized,"
    " COALESCE(SUM(CASE WHEN i.review_state='pending_owner' THEN 1 ELSE 0 END),0) AS pending_owner,"
    " COALESCE(SUM(CASE WHEN i.review_state='seen' THEN 1 ELSE 0 END),0) AS seen,"
    " COALESCE(SUM(CASE WHEN i.review_state='returned' THEN 1 ELSE 0 END),0) AS returned,"
    " COALESCE(SUM(CASE WHEN " + _UNCLASSIFIED_SQL + " THEN 1 ELSE 0 END),0) AS unclassified"
)


def compute_facets(conn: sqlite3.Connection, query: dict[str, Any], *, include_q: bool = True) -> dict[str, int]:
    where_sql, params = _filters_for(conn, query, include_tag=False, include_q=include_q)
    row = conn.execute(_FACET_SQL + _FROM_SQL + " WHERE " + where_sql, params).fetchone()
    return {
        "good": int(row["good"] or 0),
        "finalized": int(row["finalized"] or 0),
        "pending_owner": int(row["pending_owner"] or 0),
        "seen": int(row["seen"] or 0),
        "returned": int(row["returned"] or 0),
        "unclassified": int(row["unclassified"] or 0),
        "total": int(row["total"] or 0),
    }


def _paging(query: dict[str, Any]) -> tuple[int, int]:
    try:
        limit = int(query.get("limit") if query.get("limit") is not None else 50)
    except Exception:
        limit = 50
    try:
        offset = int(query.get("offset") if query.get("offset") is not None else 0)
    except Exception:
        offset = 0
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    return limit, offset


def list_images(conn: sqlite3.Connection, settings: Settings, query: dict[str, Any], actor: Actor | None = None) -> dict[str, Any]:
    where_sql, params = _filters_for(conn, query, include_tag=True, include_q=True)
    sort = str(query.get("sort") or "created_desc")
    if sort == "created_asc":
        order = " ORDER BY g.created_at ASC, i.id ASC"
    elif sort in ("created_desc", "relevance", ""):
        order = " ORDER BY g.created_at DESC, i.id DESC"
    else:
        raise unprocessable("validation_error", "sort 只能是 created_desc 或 created_asc", {"sort": sort})
    limit, offset = _paging(query)
    total = int(
        conn.execute("SELECT COUNT(*) AS c" + _FROM_SQL + " WHERE " + where_sql, params).fetchone()["c"]
    )
    rows = conn.execute(
        "SELECT i.*" + _FROM_SQL + " WHERE " + where_sql + order + " LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    items = [image_card(conn, r, actor) for r in rows]
    facets = compute_facets(conn, query, include_q=True)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
        "facets": facets,
    }


# ---------------------------------------------------------------- D11 批量读
def images_batch(conn: sqlite3.Connection, settings: Settings, ids: Any, actor: Actor | None = None) -> dict[str, Any]:
    if ids is None:
        raw_list: list[int] = []
    elif isinstance(ids, str):
        tokens = [t.strip() for t in ids.split(",") if t.strip()]
        raw_list = []
        for t in tokens:
            try:
                raw_list.append(int(t))
            except ValueError:
                raise unprocessable("validation_error", "ids 必须是逗号分隔的整数", {"token": t})
    elif isinstance(ids, (list, tuple)):
        raw_list = [int(x) for x in ids]
    else:
        raise unprocessable("validation_error", "ids 格式非法", {})
    dedup: list[int] = []
    for v in raw_list:
        if v not in dedup:
            dedup.append(v)
    if len(dedup) > 50:
        raise unprocessable("validation_error", "ids 最多 50 个", {"count": len(dedup), "max": 50})
    items: list[dict[str, Any]] = []
    missing: list[int] = []
    for iid in dedup:
        row = conn.execute("SELECT * FROM generation_items WHERE id=?", (iid,)).fetchone()
        if row is None or row["status"] != "succeeded":
            missing.append(iid)
            continue
        try:
            items.append(image_card(conn, row, actor))
        except ApiError:
            missing.append(iid)
    return {"items": items, "missing": missing}
