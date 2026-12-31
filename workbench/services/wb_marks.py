"""标记、审阅状态机与定稿（item 472 §4.6 F1–F11，§5.4 定稿授权）。"""

from __future__ import annotations

import sqlite3
from typing import Any

from ..api.actor import (
    OWNER_NAME,
    can_bot_finalize,
    require_bot,
    require_finalize_permission,
    require_owner,
)
from ..api.errors import ApiError, conflict, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..util import now_iso
from . import wb_images as images_svc
from . import wb_projects as projects_svc
from .audit import audit_event

MAX_NOTE = 200


def _review_dict(item: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(item)
    return {
        "state": d.get("review_state") or "none",
        "note": d.get("review_note") or "",
        "return_note": d.get("review_return_note") or "",
        "requested_by": d.get("review_requested_by"),
        "requested_at": d.get("review_requested_at"),
        "decided_by": d.get("review_decided_by"),
        "decided_at": d.get("review_decided_at"),
    }


def _good_dict(item: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(item)
    return {
        "marked": bool(d.get("is_good")),
        "note": d.get("good_note") or "",
        "by": d.get("good_marked_by"),
        "at": d.get("good_marked_at"),
    }


def _finalized_dict(item: sqlite3.Row | dict) -> dict[str, Any] | None:
    d = dict(item)
    if d.get("finalized_at") is None:
        return None
    return {"at": d.get("finalized_at"), "by": d.get("finalized_by"), "by_type": d.get("finalized_by_type")}


def _require_image(conn: sqlite3.Connection, iid: int) -> sqlite3.Row:
    return images_svc.get_item_row(conn, iid)


def _require_success(item: sqlite3.Row | dict, action: str = "操作") -> None:
    if item["status"] != "succeeded":
        raise conflict(
            "image_not_success",
            "仅成功生成的图片可以%s" % action,
            {"image_id": int(item["id"]), "status": item["status"]},
        )


def _validate_note(note: Any, field: str = "note") -> str:
    if note is None:
        return ""
    if not isinstance(note, str):
        raise unprocessable("note_too_long", "备注必须是文本", {"field": field})
    s = note.strip()
    if len(s) > MAX_NOTE:
        raise unprocessable("note_too_long", "备注最长 200 字", {"field": field, "length": len(s), "max": MAX_NOTE})
    return s


def _folder_id_of(conn: sqlite3.Connection, item: sqlite3.Row | dict) -> int | None:
    gen = conn.execute(
        "SELECT folder_id FROM generations WHERE id=?", (int(item["generation_id"]),)
    ).fetchone()
    return int(gen["folder_id"]) if gen is not None and gen["folder_id"] is not None else None


def _owner_mark_seen_if_pending(conn: sqlite3.Connection, iid: int, ts: str) -> bool:
    """主人对 pending_owner 图做定稿/不错/批注/已看 → 转 seen（AC-80）。"""
    row = conn.execute("SELECT review_state FROM generation_items WHERE id=?", (int(iid),)).fetchone()
    if row is not None and row["review_state"] == "pending_owner":
        conn.execute(
            "UPDATE generation_items SET review_state='seen', review_decided_by=?, review_decided_at=? WHERE id=?",
            (OWNER_NAME, ts, int(iid)),
        )
        return True
    return False


# ---------------------------------------------------------------- F1
def set_good(conn: sqlite3.Connection, settings: Settings, iid: int, actor, good: Any, note: Any) -> dict[str, Any]:
    item = _require_image(conn, iid)
    _require_success(item, "标记不错")
    if not isinstance(good, bool):
        raise unprocessable("validation_error", "good 必填且为布尔值", {"field": "good"})
    note_clean = _validate_note(note)
    ts = now_iso()
    with tx(conn):
        if good:
            conn.execute(
                "UPDATE generation_items SET is_good=1, good_note=?, good_marked_by=?, good_marked_at=? WHERE id=?",
                (note_clean, actor.name, ts, int(iid)),
            )
            if actor.kind == "owner":
                _owner_mark_seen_if_pending(conn, int(iid), ts)
        else:
            conn.execute(
                "UPDATE generation_items SET is_good=0, good_note='', good_marked_by=NULL, good_marked_at=NULL WHERE id=?",
                (int(iid),),
            )
    row = _require_image(conn, iid)
    return {"image_id": int(iid), "good": _good_dict(row), "review": _review_dict(row)}


# ---------------------------------------------------------------- F2
def review_request_mark(
    conn: sqlite3.Connection, settings: Settings, iid: int, actor, note: Any = None
) -> dict[str, Any]:
    require_bot(actor, "POST /api/wb/images/{iid}/review/request")
    item = _require_image(conn, iid)
    _require_success(item, "请主人看")
    note_clean = _validate_note(note)
    state = item["review_state"] or "none"
    ts = now_iso()
    if state == "seen":
        raise conflict(
            "review_seen_cannot_reopen",
            "该图片主人已看过，不能重新置为待主人看",
            {"image_id": int(iid), "review_state": state},
        )
    with tx(conn):
        if state == "pending_owner":
            if note is not None:
                conn.execute(
                    "UPDATE generation_items SET review_note=? WHERE id=?", (note_clean, int(iid))
                )
        else:
            conn.execute(
                """UPDATE generation_items SET review_state='pending_owner', review_note=?,
                   review_return_note='', review_requested_by=?, review_requested_at=?,
                   review_decided_by=NULL, review_decided_at=NULL WHERE id=?""",
                (note_clean, actor.name, ts, int(iid)),
            )
    row = _require_image(conn, iid)
    return {"image_id": int(iid), "review": _review_dict(row)}


# ---------------------------------------------------------------- F3
def review_withdraw(conn: sqlite3.Connection, settings: Settings, iid: int, actor) -> dict[str, Any]:
    require_bot(actor, "POST /api/wb/images/{iid}/review/withdraw")
    item = _require_image(conn, iid)
    state = item["review_state"] or "none"
    if state != "pending_owner":
        raise conflict(
            "review_not_pending",
            "只有待主人看状态的图片可以撤销",
            {"image_id": int(iid), "review_state": state},
        )
    if item["review_requested_by"] != actor.name:
        raise ApiError(
            403,
            "not_review_requester",
            "只能撤销自己标记的「待主人看」",
            {"image_id": int(iid), "requested_by": item["review_requested_by"], "actor": actor.name},
        )
    with tx(conn):
        conn.execute(
            """UPDATE generation_items SET review_state='none', review_note='', review_return_note='',
               review_requested_by=NULL, review_requested_at=NULL, review_decided_by=NULL, review_decided_at=NULL
               WHERE id=?""",
            (int(iid),),
        )
    row = _require_image(conn, iid)
    return {"image_id": int(iid), "review": _review_dict(row)}


# ---------------------------------------------------------------- F4
def review_seen(conn: sqlite3.Connection, settings: Settings, iid: int, actor) -> dict[str, Any]:
    require_owner(actor, "POST /api/wb/images/{iid}/review/seen")
    item = _require_image(conn, iid)
    state = item["review_state"] or "none"
    ts = now_iso()
    if state == "seen":
        return {"image_id": int(iid), "review": _review_dict(item)}
    if state == "none":
        raise conflict(
            "review_not_pending",
            "该图片不在待主人看或已退回状态",
            {"image_id": int(iid), "review_state": state},
        )
    with tx(conn):
        conn.execute(
            "UPDATE generation_items SET review_state='seen', review_decided_by=?, review_decided_at=? WHERE id=?",
            (OWNER_NAME, ts, int(iid)),
        )
    row = _require_image(conn, iid)
    return {"image_id": int(iid), "review": _review_dict(row)}


# ---------------------------------------------------------------- F5
def review_return(conn: sqlite3.Connection, settings: Settings, iid: int, actor, note: Any = None) -> dict[str, Any]:
    require_owner(actor, "POST /api/wb/images/{iid}/review/return")
    item = _require_image(conn, iid)
    state = item["review_state"] or "none"
    if state != "pending_owner":
        raise conflict(
            "review_not_pending",
            "只有待主人看状态的图片可以退回",
            {"image_id": int(iid), "review_state": state},
        )
    note_clean = _validate_note(note, "note")
    ts = now_iso()
    with tx(conn):
        conn.execute(
            """UPDATE generation_items SET review_state='returned', review_return_note=?,
               review_decided_by=?, review_decided_at=? WHERE id=?""",
            (note_clean, OWNER_NAME, ts, int(iid)),
        )
    row = _require_image(conn, iid)
    return {"image_id": int(iid), "review": _review_dict(row)}


# ---------------------------------------------------------------- F6
def pending_review(
    conn: sqlite3.Connection,
    settings: Settings,
    actor,
    *,
    project_id: int | None = None,
    folder_id: int | None = None,
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT i.* FROM generation_items i JOIN generations g ON g.id = i.generation_id "
        "WHERE i.review_state='pending_owner' ORDER BY i.id ASC"
    ).fetchall()
    total = len(rows)
    grouped: dict[tuple[int | None, int | None], dict[str, Any]] = {}
    filtered_total = 0
    for r in rows:
        ctx = images_svc.item_context(conn, r)
        project = ctx.get("project")
        folder = ctx.get("folder")
        pid = int(project["id"]) if project is not None else None
        fid = int(folder["id"]) if folder is not None else None
        if folder_id is not None and fid != int(folder_id):
            continue
        if project_id is not None and pid != int(project_id):
            continue
        filtered_total += 1
        key = (pid, fid)
        if key not in grouped:
            grouped[key] = {
                "project": (
                    {"id": pid, "name": project["name"]} if project is not None else {"id": None, "name": "未归类"}
                ),
                "folders": {},
            }
        fkey = fid
        if fkey not in grouped[key]["folders"]:
            grouped[key]["folders"][fkey] = {
                "folder": {"id": fid, "name": folder["name"]} if folder is not None else None,
                "images": [],
            }
        grouped[key]["folders"][fkey]["images"].append(
            images_svc.image_card_from_context(conn, ctx, actor)
        )
    # 排序：已归类按 (project_id, folder_id) 升序，未归类组最后
    def _sort_key(item: tuple[tuple[int | None, int | None], dict[str, Any]]):
        (pid, fid), _ = item
        return (1 if pid is None else 0, pid or 0, fid or 0)

    groups = []
    for _key, g in sorted(grouped.items(), key=_sort_key):
        folders = [g["folders"][fk] for fk in sorted(g["folders"].keys(), key=lambda x: (x is None, x or 0))]
        groups.append({"project": g["project"], "folders": folders})
    return {"total": total, "filtered_total": filtered_total, "groups": groups}


# ---------------------------------------------------------------- F7
def finalize_image(conn: sqlite3.Connection, settings: Settings, iid: int, actor) -> dict[str, Any]:
    kind = require_finalize_permission(actor, conn)
    item = _require_image(conn, iid)
    _require_success(item, "定稿")
    if item["finalized_at"] is not None:
        # F14：与批量路径一致——主人对已定稿且仍 pending_owner 的图调单张定稿也转 seen（幂等 changed:false）
        if kind == "owner" and (item["review_state"] or "none") == "pending_owner":
            ts = now_iso()
            with tx(conn):
                _owner_mark_seen_if_pending(conn, int(iid), ts)
            item = _require_image(conn, iid)
        return {
            "image_id": int(iid),
            "changed": False,
            "finalized": _finalized_dict(item),
            "review": _review_dict(item),
        }
    ts = now_iso()
    folder_id = _folder_id_of(conn, item)
    with tx(conn):
        conn.execute(
            "UPDATE generation_items SET finalized_at=?, finalized_by=?, finalized_by_type=? WHERE id=?",
            (ts, actor.name, kind, int(iid)),
        )
        if kind == "owner":
            # 主人定稿 pending_owner 图 → 转 seen；bot 定稿不改 review_state（AC-65/80）
            _owner_mark_seen_if_pending(conn, int(iid), ts)
        audit_event(
            conn,
            "image",
            iid,
            "image.finalize",
            {"image_id": int(iid), "actor": actor.name, "actor_type": kind, "folder_id": folder_id},
        )
    row = _require_image(conn, iid)
    return {
        "image_id": int(iid),
        "changed": True,
        "finalized": _finalized_dict(row),
        "review": _review_dict(row),
    }


# ---------------------------------------------------------------- F8
def unfinalize_image(conn: sqlite3.Connection, settings: Settings, iid: int, actor) -> dict[str, Any]:
    kind = require_finalize_permission(actor, conn)
    item = _require_image(conn, iid)
    if item["finalized_at"] is None:
        return {
            "image_id": int(iid),
            "changed": False,
            "finalized": None,
            "review": _review_dict(item),
        }
    folder_id = _folder_id_of(conn, item)
    with tx(conn):
        conn.execute(
            "UPDATE generation_items SET finalized_at=NULL, finalized_by=NULL, finalized_by_type=NULL WHERE id=?",
            (int(iid),),
        )
        audit_event(
            conn,
            "image",
            iid,
            "image.unfinalize",
            {"image_id": int(iid), "actor": actor.name, "actor_type": kind, "folder_id": folder_id},
        )
    row = _require_image(conn, iid)
    return {"image_id": int(iid), "changed": True, "finalized": None, "review": _review_dict(row)}


def _validate_batch_ids(image_ids: Any) -> list[int]:
    if not isinstance(image_ids, list) or not image_ids:
        raise unprocessable("validation_error", "image_ids 必填（1–200 个）", {})
    if len(image_ids) > 200:
        raise unprocessable("validation_error", "image_ids 最多 200 个", {"count": len(image_ids), "max": 200})
    out: list[int] = []
    for v in image_ids:
        if isinstance(v, bool) or not isinstance(v, int):
            raise unprocessable("validation_error", "image_ids 元素必须是整数", {})
        if int(v) not in out:
            out.append(int(v))
    return out


# ---------------------------------------------------------------- F9
def finalize_batch(conn: sqlite3.Connection, settings: Settings, actor, image_ids: Any) -> dict[str, Any]:
    kind = require_finalize_permission(actor, conn)
    ids = _validate_batch_ids(image_ids)
    ts = now_iso()
    finalized: list[int] = []
    skipped: list[dict[str, Any]] = []
    review_updates: list[dict[str, Any]] = []
    with tx(conn):
        for iid in ids:
            row = conn.execute("SELECT * FROM generation_items WHERE id=?", (iid,)).fetchone()
            if row is None:
                skipped.append({"image_id": iid, "reason": "image_not_found"})
                continue
            if row["status"] != "succeeded":
                skipped.append({"image_id": iid, "reason": "image_not_success"})
                continue
            if row["finalized_at"] is None:
                conn.execute(
                    "UPDATE generation_items SET finalized_at=?, finalized_by=?, finalized_by_type=? WHERE id=?",
                    (ts, actor.name, kind, iid),
                )
                folder_id = _folder_id_of(conn, row)
                audit_event(
                    conn,
                    "image",
                    iid,
                    "image.finalize",
                    {"image_id": iid, "actor": actor.name, "actor_type": kind, "folder_id": folder_id},
                )
                if kind == "owner" and _owner_mark_seen_if_pending(conn, iid, ts):
                    review_updates.append({"image_id": iid, "state": "seen"})
            elif kind == "owner" and _owner_mark_seen_if_pending(conn, iid, ts):
                review_updates.append({"image_id": iid, "state": "seen"})
            finalized.append(iid)
    return {"finalized": finalized, "skipped": skipped, "review_updates": review_updates}


# ---------------------------------------------------------------- F10
def unfinalize_batch(conn: sqlite3.Connection, settings: Settings, actor, image_ids: Any) -> dict[str, Any]:
    kind = require_finalize_permission(actor, conn)
    ids = _validate_batch_ids(image_ids)
    unfinalized: list[int] = []
    skipped: list[dict[str, Any]] = []
    with tx(conn):
        for iid in ids:
            row = conn.execute("SELECT * FROM generation_items WHERE id=?", (iid,)).fetchone()
            if row is None:
                skipped.append({"image_id": iid, "reason": "image_not_found"})
                continue
            if row["status"] != "succeeded":
                skipped.append({"image_id": iid, "reason": "image_not_success"})
                continue
            if row["finalized_at"] is not None:
                folder_id = _folder_id_of(conn, row)
                conn.execute(
                    "UPDATE generation_items SET finalized_at=NULL, finalized_by=NULL, finalized_by_type=NULL WHERE id=?",
                    (iid,),
                )
                audit_event(
                    conn,
                    "image",
                    iid,
                    "image.unfinalize",
                    {"image_id": iid, "actor": actor.name, "actor_type": kind, "folder_id": folder_id},
                )
            unfinalized.append(iid)
    return {"unfinalized": unfinalized, "skipped": skipped}


# ---------------------------------------------------------------- F11
def list_finalized(
    conn: sqlite3.Connection,
    settings: Settings,
    fid: int,
    actor,
    *,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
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
    where = "g.folder_id=? AND i.finalized_at IS NOT NULL"
    total = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM generation_items i JOIN generations g ON g.id = i.generation_id WHERE "
            + where,
            (int(fid),),
        ).fetchone()["c"]
    )
    rows = conn.execute(
        "SELECT i.* FROM generation_items i JOIN generations g ON g.id = i.generation_id WHERE "
        + where
        + " ORDER BY i.finalized_at DESC, i.id DESC LIMIT ? OFFSET ?",
        (int(fid), limit, offset),
    ).fetchall()
    items = [images_svc.image_card(conn, r, actor) for r in rows]
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }
