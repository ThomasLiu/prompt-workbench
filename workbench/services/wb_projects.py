"""项目与文件夹服务（item 472 §4.1）：CRUD、名称校验、软删、计数聚合、默认选择记忆。"""

from __future__ import annotations

import sqlite3
from typing import Any

from ..api.errors import ApiError, conflict, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..util import now_iso
from . import wb_settings as wb_settings_svc
from .audit import get_setting, set_setting

MAX_NAME_LEN = 50


def validate_name(name: Any, what: str = "名称") -> str:
    if not isinstance(name, str):
        raise unprocessable("name_invalid", "%s不能为空" % what, {})
    s = name.strip()
    if not s:
        raise unprocessable("name_invalid", "%s不能为空" % what, {})
    if len(s) > MAX_NAME_LEN:
        raise unprocessable("name_invalid", "%s最长 50 个字" % what, {"length": len(s), "max": MAX_NAME_LEN})
    if any(ord(c) < 32 for c in s):
        raise unprocessable("name_invalid", "%s不能包含控制字符" % what, {})
    return s


# ---------------------------------------------------------------- 直达 URL
def project_direct_url(pid: int) -> str:
    return "/p/%d" % int(pid)


def folder_direct_url(pid: int, fid: int) -> str:
    return "/p/%d/f/%d" % (int(pid), int(fid))


def image_direct_url(pid: int | None, fid: int | None, iid: int) -> str:
    if pid is not None and fid is not None:
        return "/p/%d/f/%d/i/%d" % (int(pid), int(fid), int(iid))
    return "/i/%d" % int(iid)


# ---------------------------------------------------------------- 行读取（软删感知）
def get_project_row(conn: sqlite3.Connection, pid: int, *, include_deleted: bool = False) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM projects WHERE id=?", (int(pid),)).fetchone()
    if not row or (not include_deleted and row["deleted_at"] is not None):
        raise not_found("项目不存在或已删除", "project_not_found", {"project_id": int(pid)})
    return row


def get_folder_row(conn: sqlite3.Connection, fid: int, *, include_deleted: bool = False) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM folders WHERE id=?", (int(fid),)).fetchone()
    if not row or (not include_deleted and row["deleted_at"] is not None):
        raise not_found("文件夹不存在或已删除", "folder_not_found", {"folder_id": int(fid)})
    return row


def folder_is_active(conn: sqlite3.Connection, folder_id: int | None) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
    """返回 (folder_row, project_row)；任一已软删或缺失时返回 (None, None)。"""
    if folder_id is None:
        return None, None
    frow = conn.execute("SELECT * FROM folders WHERE id=?", (int(folder_id),)).fetchone()
    if not frow or frow["deleted_at"] is not None:
        return None, None
    prow = conn.execute("SELECT * FROM projects WHERE id=?", (int(frow["project_id"]),)).fetchone()
    if not prow or prow["deleted_at"] is not None:
        return None, None
    return frow, prow


# ---------------------------------------------------------------- 计数
def folder_counts(conn: sqlite3.Connection, fid: int) -> dict[str, int]:
    row = conn.execute(
        """SELECT
             (SELECT COUNT(*) FROM generation_items i JOIN generations g ON g.id = i.generation_id WHERE g.folder_id=?) AS images,
             (SELECT COUNT(*) FROM generation_items i JOIN generations g ON g.id = i.generation_id WHERE g.folder_id=? AND i.finalized_at IS NOT NULL) AS finalized,
             (SELECT COUNT(*) FROM generation_items i JOIN generations g ON g.id = i.generation_id WHERE g.folder_id=? AND i.review_state='pending_owner') AS pending_owner,
             (SELECT COUNT(*) FROM generation_groups WHERE folder_id=?) AS groups,
             (SELECT COUNT(*) FROM folder_finalized_versions WHERE folder_id=?) AS versions,
             (SELECT COUNT(*) FROM folder_drafts WHERE folder_id=? AND status='draft') AS drafts""",
        (int(fid), int(fid), int(fid), int(fid), int(fid), int(fid)),
    ).fetchone()
    return {
        "images": int(row["images"] or 0),
        "finalized": int(row["finalized"] or 0),
        "pending_owner": int(row["pending_owner"] or 0),
        "groups": int(row["groups"] or 0),
        "versions": int(row["versions"] or 0),
        "drafts": int(row["drafts"] or 0),
    }


def project_counts(conn: sqlite3.Connection, pid: int) -> dict[str, int]:
    row = conn.execute(
        """SELECT
             (SELECT COUNT(*) FROM folders WHERE project_id=? AND deleted_at IS NULL) AS folders,
             (SELECT COUNT(*) FROM generation_items i JOIN generations g ON g.id = i.generation_id
                JOIN folders f ON f.id = g.folder_id AND f.deleted_at IS NULL
                JOIN projects p ON p.id = f.project_id AND p.deleted_at IS NULL
               WHERE f.project_id=?) AS images""",
        (int(pid), int(pid)),
    ).fetchone()
    return {"folders": int(row["folders"] or 0), "images": int(row["images"] or 0)}


# ---------------------------------------------------------------- 序列化
def project_dict(conn: sqlite3.Connection, row: sqlite3.Row | dict, *, with_counts: bool = True) -> dict[str, Any]:
    d = dict(row)
    out: dict[str, Any] = {
        "id": int(d["id"]),
        "name": d["name"],
        "direct_url": project_direct_url(int(d["id"])),
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }
    if with_counts:
        out["counts"] = project_counts(conn, int(d["id"]))
    if d.get("deleted_at") is not None:
        out["deleted_at"] = d["deleted_at"]
        out["deleted_by"] = d.get("deleted_by")
    return out


def folder_summary(conn: sqlite3.Connection, row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "project_id": int(d["project_id"]),
        "name": d["name"],
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
        "direct_url": folder_direct_url(int(d["project_id"]), int(d["id"])),
        "counts": folder_counts(conn, int(d["id"])),
    }


def default_selection(conn: sqlite3.Connection, fid: int) -> dict[str, Any]:
    """默认沿用选择：文件夹记忆 → 工作台最近一次 → 空（首次不预选，AC-26）。"""
    row = conn.execute("SELECT * FROM folder_generation_defaults WHERE folder_id=?", (int(fid),)).fetchone()
    if row is not None:
        items = _normalize_selection_items(_loads(row["items_json"], []))
        return {"items": items, "source": "folder", "updated_at": row["updated_at"]}
    raw = get_setting(conn, wb_settings_svc.SETTING_LAST_SELECTION, None)
    if isinstance(raw, dict):
        items = _normalize_selection_items(raw.get("items"))
        if items:
            return {"items": items, "source": "workbench", "updated_at": raw.get("updated_at")}
    return {"items": [], "source": "none", "updated_at": None}


def _loads(text: Any, default: Any) -> Any:
    import json

    try:
        return json.loads(text or "")
    except Exception:
        return default


def _normalize_selection_items(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for it in raw:
        if not isinstance(it, dict):
            continue
        mk = it.get("model_key")
        n = it.get("n")
        if not isinstance(mk, str) or not mk or not isinstance(n, int) or isinstance(n, bool) or n < 1:
            continue
        out.append({"model_key": mk, "n": n})
    return out


def save_default_selection(conn: sqlite3.Connection, fid: int, items: list[dict[str, Any]], ts: str) -> None:
    """提交成功时（同一事务内）写入文件夹默认与工作台最近一次选择。"""
    import json

    clean = [{"model_key": str(it["model_key"]), "n": int(it["n"])} for it in items]
    payload = json.dumps(clean, ensure_ascii=False)
    conn.execute(
        """INSERT INTO folder_generation_defaults(folder_id, items_json, updated_at) VALUES (?,?,?)
           ON CONFLICT(folder_id) DO UPDATE SET items_json=excluded.items_json, updated_at=excluded.updated_at""",
        (int(fid), payload, ts),
    )
    set_setting(
        conn,
        wb_settings_svc.SETTING_LAST_SELECTION,
        {"items": clean, "folder_id": int(fid), "updated_at": ts},
    )


# ---------------------------------------------------------------- 项目
def list_projects(conn: sqlite3.Connection, settings: Settings, actor, *, include_deleted: bool = False) -> dict[str, Any]:
    if include_deleted:
        rows = conn.execute("SELECT * FROM projects ORDER BY created_at ASC, id ASC").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM projects WHERE deleted_at IS NULL ORDER BY created_at ASC, id ASC"
        ).fetchall()
    return {"items": [project_dict(conn, r) for r in rows]}


def create_project(conn: sqlite3.Connection, settings: Settings, actor, name: Any) -> dict[str, Any]:
    clean = validate_name(name, "项目名称")
    ts = now_iso()
    existing = conn.execute(
        "SELECT id FROM projects WHERE name=? AND deleted_at IS NULL", (clean,)
    ).fetchone()
    if existing:
        raise conflict("project_name_taken", "已存在同名项目「%s」" % clean, {"name": clean})
    try:
        with tx(conn):
            cur = conn.execute(
                "INSERT INTO projects(name, created_by, created_at, updated_at) VALUES (?,?,?,?)",
                (clean, actor.name, ts, ts),
            )
            pid = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        raise conflict("project_name_taken", "已存在同名项目「%s」" % clean, {"name": clean})
    row = conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    return {"project": project_dict(conn, row)}


def get_project(conn: sqlite3.Connection, settings: Settings, pid: int) -> dict[str, Any]:
    row = get_project_row(conn, pid)
    folders = conn.execute(
        "SELECT * FROM folders WHERE project_id=? AND deleted_at IS NULL ORDER BY created_at ASC, id ASC",
        (int(pid),),
    ).fetchall()
    return {"project": project_dict(conn, row), "folders": [folder_summary(conn, f) for f in folders]}


def patch_project(conn: sqlite3.Connection, settings: Settings, actor, pid: int, name: Any) -> dict[str, Any]:
    row = get_project_row(conn, pid)
    clean = validate_name(name, "项目名称")
    dup = conn.execute(
        "SELECT id FROM projects WHERE name=? AND deleted_at IS NULL AND id<>?", (clean, int(pid))
    ).fetchone()
    if dup:
        raise conflict("project_name_taken", "已存在同名项目「%s」" % clean, {"name": clean})
    try:
        with tx(conn):
            conn.execute(
                "UPDATE projects SET name=?, updated_at=? WHERE id=?", (clean, now_iso(), int(pid))
            )
    except sqlite3.IntegrityError:
        raise conflict("project_name_taken", "已存在同名项目「%s」" % clean, {"name": clean})
    row = conn.execute("SELECT * FROM projects WHERE id=?", (int(row["id"]),)).fetchone()
    return {"project": project_dict(conn, row)}


def delete_project(conn: sqlite3.Connection, settings: Settings, actor, pid: int) -> dict[str, Any]:
    row = get_project_row(conn, pid)
    ts = now_iso()
    with tx(conn):
        folders = conn.execute(
            "SELECT id FROM folders WHERE project_id=? AND deleted_at IS NULL", (int(pid),)
        ).fetchall()
        folder_ids = [int(f["id"]) for f in folders]
        for fid in folder_ids:
            conn.execute(
                "UPDATE folders SET deleted_at=?, deleted_by=?, updated_at=? WHERE id=?",
                (ts, actor.name, ts, fid),
            )
        conn.execute(
            "UPDATE projects SET deleted_at=?, deleted_by=?, updated_at=? WHERE id=?",
            (ts, actor.name, ts, int(pid)),
        )
    return {"project_id": int(row["id"]), "deleted_folder_ids": folder_ids, "images_preserved": True}


# ---------------------------------------------------------------- 文件夹
def list_folders(conn: sqlite3.Connection, settings: Settings, pid: int, *, name: str | None = None) -> dict[str, Any]:
    get_project_row(conn, pid)
    if name is not None:
        clean = str(name).strip()
        rows = conn.execute(
            "SELECT * FROM folders WHERE project_id=? AND deleted_at IS NULL AND name=? ORDER BY created_at ASC, id ASC",
            (int(pid), clean),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM folders WHERE project_id=? AND deleted_at IS NULL ORDER BY created_at ASC, id ASC",
            (int(pid),),
        ).fetchall()
    return {"items": [folder_summary(conn, r) for r in rows]}


def create_folder(conn: sqlite3.Connection, settings: Settings, actor, pid: int, name: Any) -> dict[str, Any]:
    get_project_row(conn, pid)
    clean = validate_name(name, "文件夹名称")
    dup = conn.execute(
        "SELECT id FROM folders WHERE project_id=? AND name=? AND deleted_at IS NULL", (int(pid), clean)
    ).fetchone()
    if dup:
        raise conflict("folder_name_taken", "该项目下已存在同名文件夹「%s」" % clean, {"name": clean})
    ts = now_iso()
    try:
        with tx(conn):
            cur = conn.execute(
                "INSERT INTO folders(project_id, name, created_by, created_at, updated_at) VALUES (?,?,?,?,?)",
                (int(pid), clean, actor.name, ts, ts),
            )
            fid = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        raise conflict("folder_name_taken", "该项目下已存在同名文件夹「%s」" % clean, {"name": clean})
    row = conn.execute("SELECT * FROM folders WHERE id=?", (fid,)).fetchone()
    return {"folder": folder_summary(conn, row)}


def _version_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "folder_id": int(d["folder_id"]),
        "version_no": int(d["version_no"]),
        "positive": d["positive"],
        "negative": d["negative"] or "",
        "note": d["note"] or "",
        "source_draft_id": d.get("source_draft_id"),
        "finalized_by": d.get("finalized_by") or "主人",
        "finalized_by_type": d.get("finalized_by_type") or "owner",
        "finalized_at": d.get("finalized_at"),
        "label": "v%d" % int(d["version_no"]),
    }


def current_version_row(conn: sqlite3.Connection, fid: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM folder_finalized_versions WHERE folder_id=? ORDER BY version_no DESC LIMIT 1",
        (int(fid),),
    ).fetchone()


def get_folder(conn: sqlite3.Connection, settings: Settings, fid: int) -> dict[str, Any]:
    row = get_folder_row(conn, fid)
    prow = conn.execute("SELECT * FROM projects WHERE id=?", (int(row["project_id"]),)).fetchone()
    detail = folder_summary(conn, row)
    detail.update(
        {
            "project": {"id": int(prow["id"]), "name": prow["name"]} if prow else None,
            "current_version": (
                _version_dict(current_version_row(conn, int(fid)))
                if current_version_row(conn, int(fid)) is not None
                else None
            ),
            "chat_assistant_name": wb_settings_svc.chat_assistant_name(conn),
            "default_selection": default_selection(conn, int(fid)),
            "deleted_at": None,
        }
    )
    return {"folder": detail}


def patch_folder(conn: sqlite3.Connection, settings: Settings, actor, fid: int, name: Any) -> dict[str, Any]:
    row = get_folder_row(conn, fid)
    clean = validate_name(name, "文件夹名称")
    dup = conn.execute(
        "SELECT id FROM folders WHERE project_id=? AND name=? AND deleted_at IS NULL AND id<>?",
        (int(row["project_id"]), clean, int(fid)),
    ).fetchone()
    if dup:
        raise conflict("folder_name_taken", "该项目下已存在同名文件夹「%s」" % clean, {"name": clean})
    try:
        with tx(conn):
            conn.execute("UPDATE folders SET name=?, updated_at=? WHERE id=?", (clean, now_iso(), int(fid)))
    except sqlite3.IntegrityError:
        raise conflict("folder_name_taken", "该项目下已存在同名文件夹「%s」" % clean, {"name": clean})
    row = conn.execute("SELECT * FROM folders WHERE id=?", (int(fid),)).fetchone()
    return {"folder": folder_summary(conn, row)}


def delete_folder(conn: sqlite3.Connection, settings: Settings, actor, fid: int) -> dict[str, Any]:
    row = get_folder_row(conn, fid)
    ts = now_iso()
    with tx(conn):
        conn.execute(
            "UPDATE folders SET deleted_at=?, deleted_by=?, updated_at=? WHERE id=?",
            (ts, actor.name, ts, int(fid)),
        )
    return {"folder_id": int(row["id"]), "images_unfiled": True, "ledger_unchanged": True}


def folder_counts_response(conn: sqlite3.Connection, settings: Settings, fid: int) -> dict[str, Any]:
    get_folder_row(conn, fid)
    return {"counts": folder_counts(conn, int(fid))}
