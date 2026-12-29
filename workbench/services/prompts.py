"""提示词条目 CRUD、搜索、标签、归档。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import nullcontext
from typing import Any

from ..api.errors import ApiError
from ..db import tx
from ..util import content_hash, now_iso
from .audit import audit_event
from .versions import get_prompt_row, version_row_to_dict


def clean_title(title: Any) -> str:
    if not isinstance(title, str):
        raise ApiError(422, "validation_error", "标题必须是字符串")
    t = title.strip()
    if not t:
        raise ApiError(422, "validation_error", "标题不能为空")
    if len(t) > 200:
        raise ApiError(422, "validation_error", "标题最长 200 字")
    return t


def clean_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str):
        tags = [x.strip() for x in tags.split(",")]
    if not isinstance(tags, (list, tuple)):
        raise ApiError(422, "validation_error", "tags 必须是字符串数组")
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        if not isinstance(t, str):
            raise ApiError(422, "validation_error", "tags 必须是字符串数组")
        s = t.strip()
        if not s:
            continue
        if len(s) > 50:
            raise ApiError(422, "validation_error", "单个标签最长 50 字")
        if s not in seen:
            seen.add(s)
            out.append(s)
    if len(out) > 50:
        raise ApiError(422, "validation_error", "标签最多 50 个")
    return out


def _load_tags(row: sqlite3.Row | dict) -> list[str]:
    try:
        val = json.loads(row["tags_json"] or "[]")
        return val if isinstance(val, list) else []
    except Exception:
        return []


def prompt_row_to_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "title": d["title"],
        "description": d.get("description") or "",
        "tags": _load_tags(d),
        "head_version_id": d.get("head_version_id"),
        "archived": d.get("archived_at") is not None,
        "archived_at": d.get("archived_at"),
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def _version_meta(row: sqlite3.Row) -> dict[str, Any]:
    return version_row_to_dict(row, preview_len=120)


def create_prompt(
    conn: sqlite3.Connection,
    *,
    title: str,
    tags: Any = None,
    description: str = "",
    positive: str = "",
    negative: str = "",
    note: str = "",
    source: str = "manual",
    source_ref_id: Any = None,
    in_tx: bool = False,
) -> dict[str, Any]:
    title = clean_title(title)
    tags_list = clean_tags(tags or [])
    description = description or ""
    positive = positive if isinstance(positive, str) else ""
    negative = negative if isinstance(negative, str) else ""
    note = note if isinstance(note, str) else ""
    if source not in ("manual", "chat_rewrite", "img2prompt", "rollback_copy", "import"):
        raise ApiError(422, "validation_error", "source 非法")
    ts = now_iso()
    chash = content_hash(positive, negative)
    with (nullcontext() if in_tx else tx(conn)):
        cur = conn.execute(
            "INSERT INTO prompts(title, description, tags_json, head_version_id, archived_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (title, description, json.dumps(tags_list, ensure_ascii=False), None, None, ts, ts),
        )
        prompt_id = int(cur.lastrowid)
        vcur = conn.execute(
            """INSERT INTO prompt_versions
               (prompt_id, version_no, parent_version_id, positive, negative, note, source, source_ref_id,
                content_hash, created_by, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                prompt_id,
                1,
                None,
                positive,
                negative,
                note,
                source,
                str(source_ref_id) if source_ref_id is not None else None,
                chash,
                "owner",
                ts,
            ),
        )
        version_id = int(vcur.lastrowid)
        conn.execute(
            "UPDATE prompts SET head_version_id=?, updated_at=? WHERE id=?", (version_id, ts, prompt_id)
        )
        audit_event(
            conn,
            "prompt",
            prompt_id,
            "prompt.create",
            {
                "prompt_id": prompt_id,
                "version_id": version_id,
                "version_no": 1,
                "content_hash": chash,
                "source": source,
                "source_ref_id": source_ref_id,
            },
        )
    prow = get_prompt_row(conn, prompt_id)
    vrow = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (version_id,)).fetchone()
    return {"prompt": prompt_row_to_dict(prow), "head_version": version_row_to_dict(vrow)}


def _escape_like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_prompts(
    conn: sqlite3.Connection,
    *,
    query: str | None = None,
    tag: str | None = None,
    include_archived: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    where = ["1=1"]
    params: list[Any] = []
    if not include_archived:
        where.append("p.archived_at IS NULL")
    if tag:
        where.append("EXISTS (SELECT 1 FROM json_each(p.tags_json) WHERE json_each.value = ?)")
        params.append(tag)
    if query and query.strip():
        pat = "%" + _escape_like(query.strip()) + "%"
        where.append(
            "(p.title LIKE ? ESCAPE '\\' OR p.description LIKE ? ESCAPE '\\' OR p.tags_json LIKE ? ESCAPE '\\' "
            "OR EXISTS (SELECT 1 FROM prompt_versions v WHERE v.prompt_id = p.id AND "
            "(v.positive LIKE ? ESCAPE '\\' OR v.negative LIKE ? ESCAPE '\\' OR v.note LIKE ? ESCAPE '\\')))"
        )
        params.extend([pat] * 6)
    sql = (
        "SELECT p.* FROM prompts p WHERE "
        + " AND ".join(where)
        + " ORDER BY p.updated_at DESC, p.id DESC LIMIT ? OFFSET ?"
    )
    params.extend([limit, offset])
    rows = conn.execute(sql, params).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        pid = int(r["id"])
        head = None
        if r["head_version_id"] is not None:
            hv = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (r["head_version_id"],)).fetchone()
            if hv:
                head = {
                    "id": int(hv["id"]),
                    "version_no": int(hv["version_no"]),
                    "positive_preview": " ".join((hv["positive"] or "").split())[:60],
                    "note": hv["note"] or "",
                }
        vcount = int(
            conn.execute("SELECT COUNT(*) AS c FROM prompt_versions WHERE prompt_id=?", (pid,)).fetchone()["c"]
        )
        thumb_rows = conn.execute(
            "SELECT i.id FROM generation_items i JOIN generations g ON g.id = i.generation_id "
            "WHERE g.prompt_id=? AND i.status='succeeded' AND i.output_rel_path IS NOT NULL "
            "ORDER BY g.created_at DESC, g.id DESC, i.id DESC LIMIT 3",
            (pid,),
        ).fetchall()
        last_gen = conn.execute(
            "SELECT status FROM generations WHERE prompt_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
            (pid,),
        ).fetchone()
        out.append(
            {
                **prompt_row_to_dict(r),
                "head_version": head,
                "versions_count": vcount,
                "latest_thumbs": ["/api/generation-items/%d/image" % int(t["id"]) for t in thumb_rows],
                "last_generation_status": last_gen["status"] if last_gen else None,
            }
        )
    return out


def _recent_generations(conn: sqlite3.Connection, prompt_id: int, limit: int = 10) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM generations WHERE prompt_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
        (int(prompt_id), int(limit)),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for g in rows:
        items = conn.execute(
            "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (int(g["id"]),)
        ).fetchall()
        out.append(
            {
                "id": int(g["id"]),
                "prompt_id": int(g["prompt_id"]),
                "prompt_version_id": int(g["prompt_version_id"]),
                "model_key": g["model_key"],
                "mode": g["mode"],
                "requested_n": int(g["requested_n"]),
                "status": g["status"],
                "est_cost_cny": g["est_cost_cny"],
                "total_cost_cny": float(g["total_cost_cny"] or 0),
                "error_code": g["error_code"],
                "error_message": g["error_message"],
                "created_at": g["created_at"],
                "started_at": g["started_at"],
                "finished_at": g["finished_at"],
                "items": [
                    {
                        "id": int(it["id"]),
                        "idx": int(it["idx"]),
                        "status": it["status"],
                        "provider": it["provider"],
                        "model": it["model"],
                        "size": it["size"],
                        "cached": bool(it["cached"]),
                        "cost_cny": float(it["cost_cny"] or 0),
                        "output_url": (
                            "/api/generation-items/%d/image" % int(it["id"])
                            if it["output_rel_path"]
                            else None
                        ),
                        "error_code": it["error_code"],
                        "error_message": it["error_message"],
                    }
                    for it in items
                ],
            }
        )
    return out


def _threads_for_prompt(conn: sqlite3.Connection, prompt_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM chat_threads WHERE prompt_id=? ORDER BY updated_at DESC, id DESC", (int(prompt_id),)
    ).fetchall()
    out: list[dict[str, Any]] = []
    for t in rows:
        count = int(
            conn.execute("SELECT COUNT(*) AS c FROM chat_messages WHERE thread_id=?", (int(t["id"]),)).fetchone()["c"]
        )
        last = conn.execute(
            "SELECT role, content, created_at FROM chat_messages WHERE thread_id=? ORDER BY id DESC LIMIT 1",
            (int(t["id"]),),
        ).fetchone()
        preview = ""
        if last:
            txt = last["content"] or ""
            if last["role"] == "assistant":
                try:
                    parsed = json.loads(txt)
                    if isinstance(parsed, dict):
                        txt = str(parsed.get("reply") or parsed.get("positive") or "")
                except Exception:
                    pass
            preview = " ".join(txt.split())[:60]
        out.append(
            {
                "id": int(t["id"]),
                "prompt_id": int(t["prompt_id"]),
                "title": t["title"],
                "created_at": t["created_at"],
                "updated_at": t["updated_at"],
                "message_count": count,
                "last_message_preview": preview,
            }
        )
    return out


def get_prompt_detail(conn: sqlite3.Connection, prompt_id: int) -> dict[str, Any]:
    prow = get_prompt_row(conn, prompt_id)
    head = None
    if prow["head_version_id"] is not None:
        hv = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (prow["head_version_id"],)).fetchone()
        if hv:
            head = version_row_to_dict(hv)
    vrows = conn.execute(
        "SELECT * FROM prompt_versions WHERE prompt_id=? ORDER BY version_no ASC", (int(prompt_id),)
    ).fetchall()
    return {
        "prompt": prompt_row_to_dict(prow),
        "head_version": head,
        "versions": [_version_meta(v) for v in vrows],
        "threads": _threads_for_prompt(conn, prompt_id),
        "recent_generations": _recent_generations(conn, prompt_id, limit=10),
    }


def update_prompt(
    conn: sqlite3.Connection,
    prompt_id: int,
    *,
    title: Any = None,
    description: Any = None,
    tags: Any = None,
    archived: Any = None,
) -> dict[str, Any]:
    prow = get_prompt_row(conn, prompt_id)
    sets: list[str] = []
    vals: list[Any] = []
    fields: list[str] = []
    ts = now_iso()
    if title is not None:
        sets.append("title=?")
        vals.append(clean_title(title))
        fields.append("title")
    if description is not None:
        if not isinstance(description, str):
            raise ApiError(422, "validation_error", "description 必须是字符串")
        sets.append("description=?")
        vals.append(description)
        fields.append("description")
    if tags is not None:
        sets.append("tags_json=?")
        vals.append(json.dumps(clean_tags(tags), ensure_ascii=False))
        fields.append("tags")
    if archived is not None:
        if not isinstance(archived, bool):
            raise ApiError(422, "validation_error", "archived 必须是布尔值")
        if archived and prow["archived_at"] is None:
            sets.append("archived_at=?")
            vals.append(ts)
        elif not archived and prow["archived_at"] is not None:
            sets.append("archived_at=?")
            vals.append(None)
        fields.append("archived")
    sets.append("updated_at=?")
    vals.append(ts)
    with tx(conn):
        conn.execute("UPDATE prompts SET %s WHERE id=?" % ", ".join(sets), vals + [int(prompt_id)])
        audit_event(
            conn,
            "prompt",
            prompt_id,
            "prompt.update",
            {"prompt_id": int(prompt_id), "fields": fields},
        )
    prow2 = get_prompt_row(conn, prompt_id)
    return prompt_row_to_dict(prow2)
