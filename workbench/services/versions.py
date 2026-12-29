"""提示词版本（不可变）：创建、回滚（只改 head）、分支复制、diff。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import nullcontext
from typing import Any

from ..api.errors import ApiError, bad_request, conflict, not_found
from ..db import tx
from ..util import content_hash, now_iso
from .audit import audit_event
from .diffing import diff_fields

VALID_SOURCES = ("manual", "chat_rewrite", "img2prompt", "rollback_copy", "import")


def version_row_to_dict(row: sqlite3.Row | dict, preview_len: int | None = None) -> dict[str, Any]:
    d = dict(row)
    positive = d.get("positive") or ""
    negative = d.get("negative") or ""
    out = {
        "id": int(d["id"]),
        "prompt_id": int(d["prompt_id"]),
        "version_no": int(d["version_no"]),
        "parent_version_id": d.get("parent_version_id"),
        "positive": positive,
        "negative": negative,
        "note": d.get("note") or "",
        "source": d.get("source"),
        "source_ref_id": d.get("source_ref_id"),
        "content_hash": d.get("content_hash"),
        "created_by": d.get("created_by") or "owner",
        "created_at": d["created_at"],
        "chars": len(positive),
    }
    if preview_len is not None:
        out["positive_preview"] = " ".join(positive.split())[:preview_len]
        out["negative_preview"] = " ".join(negative.split())[:preview_len]
        out.pop("positive", None)
        out.pop("negative", None)
    return out


def get_prompt_row(conn: sqlite3.Connection, prompt_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM prompts WHERE id=?", (int(prompt_id),)).fetchone()
    if not row:
        raise not_found("提示词不存在", "prompt_not_found")
    return row


def get_version_row(conn: sqlite3.Connection, prompt_id: int, version_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM prompt_versions WHERE id=? AND prompt_id=?", (int(version_id), int(prompt_id))
    ).fetchone()
    if not row:
        raise not_found("版本不存在", "version_not_found")
    return row


def list_versions(conn: sqlite3.Connection, prompt_id: int) -> list[dict[str, Any]]:
    get_prompt_row(conn, prompt_id)
    rows = conn.execute(
        "SELECT * FROM prompt_versions WHERE prompt_id=? ORDER BY version_no ASC", (int(prompt_id),)
    ).fetchall()
    return [version_row_to_dict(r, preview_len=120) for r in rows]


def create_version(
    conn: sqlite3.Connection,
    prompt_id: int,
    *,
    positive: str,
    negative: str = "",
    note: str = "",
    parent_version_id: int | None = None,
    source: str = "manual",
    source_ref_id: Any = None,
    set_head: bool = True,
    allow_duplicate: bool = False,
    validate_parent: bool = True,
    in_tx: bool = False,
) -> dict[str, Any]:
    if source not in VALID_SOURCES:
        raise ApiError(422, "validation_error", "版本来源 source 非法", {"allowed": list(VALID_SOURCES)})
    if not isinstance(positive, str):
        raise ApiError(422, "validation_error", "positive 必须是字符串")
    if negative is None:
        negative = ""
    if note is None:
        note = ""
    if not isinstance(negative, str) or not isinstance(note, str):
        raise ApiError(422, "validation_error", "negative/note 必须是字符串")

    prompt = get_prompt_row(conn, prompt_id)
    if parent_version_id is not None:
        parent_row = conn.execute(
            "SELECT * FROM prompt_versions WHERE id=? AND prompt_id=?",
            (int(parent_version_id), int(prompt_id)),
        ).fetchone()
        if not parent_row:
            raise bad_request("parent_version_id 不属于该提示词", "version_parent_mismatch")
    elif validate_parent:
        parent_version_id = prompt["head_version_id"]

    chash = content_hash(positive, negative)
    ts = now_iso()
    tx_ctx = nullcontext() if in_tx else tx(conn)
    with tx_ctx:
        dup = conn.execute(
            "SELECT id, version_no FROM prompt_versions WHERE prompt_id=? AND content_hash=? ORDER BY version_no ASC LIMIT 1",
            (int(prompt_id), chash),
        ).fetchone()
        if dup and not allow_duplicate:
            raise conflict(
                "duplicate_version",
                "内容与已有版本相同（v%d）" % int(dup["version_no"]),
                {
                    "existing_version_id": int(dup["id"]),
                    "existing_version_no": int(dup["version_no"]),
                    "content_hash": chash,
                },
            )
        row = conn.execute(
            "SELECT COALESCE(MAX(version_no), 0) AS mx FROM prompt_versions WHERE prompt_id=?",
            (int(prompt_id),),
        ).fetchone()
        next_no = int(row["mx"]) + 1
        cur = conn.execute(
            """INSERT INTO prompt_versions
               (prompt_id, version_no, parent_version_id, positive, negative, note, source, source_ref_id,
                content_hash, created_by, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                int(prompt_id),
                next_no,
                int(parent_version_id) if parent_version_id is not None else None,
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
        vid = int(cur.lastrowid)
        if set_head:
            conn.execute(
                "UPDATE prompts SET head_version_id=?, updated_at=? WHERE id=?",
                (vid, ts, int(prompt_id)),
            )
        else:
            conn.execute("UPDATE prompts SET updated_at=? WHERE id=?", (ts, int(prompt_id)))
        audit_event(
            conn,
            "version",
            vid,
            "version.create",
            {
                "prompt_id": int(prompt_id),
                "version_id": vid,
                "version_no": next_no,
                "parent_version_id": int(parent_version_id) if parent_version_id is not None else None,
                "source": source,
                "content_hash": chash,
                "source_ref_id": source_ref_id,
            },
        )
    vrow = conn.execute("SELECT * FROM prompt_versions WHERE id=?", (vid,)).fetchone()
    return version_row_to_dict(vrow)


def rollback_head(conn: sqlite3.Connection, prompt_id: int, version_id: int) -> dict[str, Any]:
    prompt = get_prompt_row(conn, prompt_id)
    vrow = get_version_row(conn, prompt_id, version_id)
    ts = now_iso()
    prev = prompt["head_version_id"]
    with tx(conn):
        conn.execute(
            "UPDATE prompts SET head_version_id=?, updated_at=? WHERE id=?",
            (int(version_id), ts, int(prompt_id)),
        )
        audit_event(
            conn,
            "prompt",
            prompt_id,
            "version.rollback",
            {
                "prompt_id": int(prompt_id),
                "from_head": prev,
                "to_version_id": int(version_id),
                "version_no": int(vrow["version_no"]),
                "content_hash": vrow["content_hash"],
            },
        )
    return {
        "prompt_id": int(prompt_id),
        "head_version_id": int(version_id),
        "head_version_no": int(vrow["version_no"]),
        "previous_head_version_id": prev,
    }


def branch_version(conn: sqlite3.Connection, prompt_id: int, version_id: int, set_head: bool = True) -> dict[str, Any]:
    src = get_version_row(conn, prompt_id, version_id)
    return create_version(
        conn,
        prompt_id,
        positive=src["positive"],
        negative=src["negative"],
        note=src["note"],
        parent_version_id=int(version_id),
        source="rollback_copy",
        source_ref_id=str(version_id),
        set_head=set_head,
        allow_duplicate=True,
    )


def diff_versions(conn: sqlite3.Connection, prompt_id: int, from_vid: int, to_vid: int) -> dict[str, Any]:
    get_prompt_row(conn, prompt_id)
    a = get_version_row(conn, prompt_id, from_vid)
    b = get_version_row(conn, prompt_id, to_vid)
    res = diff_fields(
        {"positive": a["positive"], "negative": a["negative"]},
        {"positive": b["positive"], "negative": b["negative"]},
    )
    return {
        "prompt_id": int(prompt_id),
        "from_version": {
            "id": int(a["id"]),
            "version_no": int(a["version_no"]),
            "content_hash": a["content_hash"],
        },
        "to_version": {
            "id": int(b["id"]),
            "version_no": int(b["version_no"]),
            "content_hash": b["content_hash"],
        },
        "fields": res["fields"],
        "identical": res["identical"],
    }
