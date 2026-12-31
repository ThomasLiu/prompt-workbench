"""文件夹会话、草稿与敲定版本（item 472 §4.3，C1–C10）。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..api.actor import (
    OWNER_NAME,
    get_chat_assistant_name,
    require_assistant,
    require_owner,
)
from ..api.errors import conflict, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..util import now_iso
from . import assistant_delivery as delivery_svc
from . import wb_projects as projects_svc

MAX_BODY = 4000
MAX_DRAFT_SIDE = 1000
MAX_TOKEN = 200
DRAFT_STATUSES = ("draft", "finalized", "discarded")


def _loads(text: Any, default: Any) -> Any:
    try:
        return json.loads(text or "")
    except Exception:
        return default


def version_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "folder_id": int(d["folder_id"]),
        "version_no": int(d["version_no"]),
        "positive": d["positive"],
        "negative": d["negative"] or "",
        "note": d["note"] or "",
        "source_draft_id": d.get("source_draft_id"),
        "finalized_by": d.get("finalized_by") or OWNER_NAME,
        "finalized_by_type": d.get("finalized_by_type") or "owner",
        "finalized_at": d.get("finalized_at"),
        "label": "v%d" % int(d["version_no"]),
    }


def draft_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    cited = _loads(d.get("cited_annotation_ids_json"), [])
    if not isinstance(cited, list):
        cited = []
    return {
        "id": int(d["id"]),
        "folder_id": int(d["folder_id"]),
        "message_id": d.get("message_id"),
        "positive": d["positive"],
        "negative": d["negative"] or "",
        "note": d["note"] or "",
        "author": d["author"],
        "author_type": d.get("author_type") or "bot",
        "editor_name": d.get("editor_name"),
        "edited_at": d.get("edited_at"),
        "cited_annotation_ids": cited,
        "status": d["status"],
        "finalized_version_id": d.get("finalized_version_id"),
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def message_dict(conn: sqlite3.Connection, row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    meta = _loads(d.get("meta_json"), {})
    if not isinstance(meta, dict):
        meta = {}
    attachments = meta.get("attachments") if isinstance(meta.get("attachments"), dict) else {}
    image_ids = attachments.get("image_ids") if isinstance(attachments.get("image_ids"), list) else []
    annotation_ids = attachments.get("annotation_ids") if isinstance(attachments.get("annotation_ids"), list) else []
    annotation_replies = meta.get("annotation_replies") if isinstance(meta.get("annotation_replies"), list) else []
    draft_obj = None
    drow = conn.execute(
        "SELECT * FROM folder_drafts WHERE message_id=? ORDER BY id DESC LIMIT 1", (int(d["id"]),)
    ).fetchone()
    if drow is not None:
        draft_obj = draft_dict(drow)
    review_req = None
    if d.get("review_request_id") is not None:
        rrow = conn.execute(
            "SELECT * FROM review_requests WHERE id=?", (int(d["review_request_id"]),)
        ).fetchone()
        if rrow is not None:
            review_req = {
                "id": int(rrow["id"]),
                "image_count": int(rrow["image_count"]),
                "annotation_count": int(rrow["annotation_count"]),
            }
    return {
        "id": int(d["id"]),
        "folder_id": int(d["folder_id"]),
        "sender_type": d["sender_type"],
        "sender_name": d["sender_name"],
        "kind": d.get("kind") or "text",
        "body": d.get("body") or "",
        "reply_to_id": d.get("reply_to_id"),
        "draft": draft_obj,
        "review_request": review_req,
        "attachments": {"image_ids": image_ids, "annotation_ids": annotation_ids},
        "annotation_replies": annotation_replies,
        "delivery_status": d.get("delivery_status") or "not_applicable",
        "delivery_error": d.get("delivery_error_message"),
        "delivery_error_code": d.get("delivery_error_code"),
        "delivery_attempts": int(d.get("delivery_attempts") or 0),
        "delivered_at": d.get("delivered_at"),
        "client_token": d.get("client_token"),
        "created_at": d.get("created_at"),
    }


def get_message_row(conn: sqlite3.Connection, fid: int, mid: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM folder_messages WHERE id=? AND folder_id=?", (int(mid), int(fid))
    ).fetchone()
    if row is None:
        raise not_found("消息不存在", "message_not_found", {"message_id": int(mid), "folder_id": int(fid)})
    return row


def list_messages(
    conn: sqlite3.Connection,
    settings: Settings,
    fid: int,
    *,
    after_id: int | None = None,
    before_id: int | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    try:
        limit = int(limit)
    except Exception:
        limit = 100
    limit = max(1, min(limit, 200))
    where = ["folder_id=?"]
    params: list[Any] = [int(fid)]
    if after_id is not None:
        where.append("id > ?")
        params.append(int(after_id))
    if before_id is not None:
        where.append("id < ?")
        params.append(int(before_id))
    total = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM folder_messages WHERE " + " AND ".join(where), params
        ).fetchone()["c"]
    )
    if before_id is not None and after_id is None:
        rows = conn.execute(
            "SELECT * FROM folder_messages WHERE "
            + " AND ".join(where)
            + " ORDER BY id DESC LIMIT ?",
            params + [limit],
        ).fetchall()
        rows = list(reversed(rows))
    else:
        rows = conn.execute(
            "SELECT * FROM folder_messages WHERE "
            + " AND ".join(where)
            + " ORDER BY id ASC LIMIT ?",
            params + [limit],
        ).fetchall()
    assistant_name = get_chat_assistant_name(conn)
    return {
        "assistant_name": assistant_name,
        "assistant_set": bool(assistant_name),
        "items": [message_dict(conn, r) for r in rows],
        "has_more": total > len(rows),
    }


# ---------------------------------------------------------------- 校验辅助
def _validate_token(token: Any) -> str:
    if not isinstance(token, str) or not token.strip():
        raise unprocessable("validation_error", "client_token 必填（幂等键）", {})
    t = token.strip()
    if len(t) > MAX_TOKEN:
        raise unprocessable("validation_error", "client_token 最长 200 字符", {})
    return t


def _validate_reply_to(conn: sqlite3.Connection, fid: int, reply_to_id: Any) -> int | None:
    if reply_to_id is None:
        return None
    if isinstance(reply_to_id, bool) or not isinstance(reply_to_id, int):
        raise unprocessable("validation_error", "reply_to_id 必须是整数", {})
    row = conn.execute(
        "SELECT id FROM folder_messages WHERE id=? AND folder_id=?", (int(reply_to_id), int(fid))
    ).fetchone()
    if row is None:
        raise unprocessable("validation_error", "reply_to_id 不属于该文件夹", {"reply_to_id": reply_to_id})
    return int(reply_to_id)


def _annotation_in_folder(conn: sqlite3.Connection, annotation_id: Any, fid: int) -> sqlite3.Row | None:
    if isinstance(annotation_id, bool) or not isinstance(annotation_id, int):
        return None
    return conn.execute(
        """SELECT a.* FROM annotations a
           JOIN generation_items i ON i.id = a.image_id
           JOIN generations g ON g.id = i.generation_id
           WHERE a.id=? AND g.folder_id=?""",
        (int(annotation_id), int(fid)),
    ).fetchone()


def _validate_draft_input(conn: sqlite3.Connection, fid: int, draft: Any) -> dict[str, Any]:
    if not isinstance(draft, dict):
        raise unprocessable("draft_invalid", "草稿必须是对象", {})
    positive = draft.get("positive")
    if not isinstance(positive, str) or not positive.strip():
        raise unprocessable("draft_invalid", "提示词正文不能为空", {"field": "positive"})
    positive = positive.strip()
    if len(positive) > MAX_BODY:
        raise unprocessable("draft_invalid", "提示词正文最长 4000 字", {"field": "positive", "max": MAX_BODY})
    negative = draft.get("negative")
    if negative is None:
        negative = ""
    if not isinstance(negative, str):
        raise unprocessable("draft_invalid", "负向词必须是文本", {"field": "negative"})
    if len(negative) > MAX_DRAFT_SIDE:
        raise unprocessable("draft_invalid", "负向词最长 1000 字", {"field": "negative", "max": MAX_DRAFT_SIDE})
    note = draft.get("note")
    if note is None:
        note = ""
    if not isinstance(note, str):
        raise unprocessable("draft_invalid", "说明必须是文本", {"field": "note"})
    if len(note) > MAX_DRAFT_SIDE:
        raise unprocessable("draft_invalid", "说明最长 1000 字", {"field": "note", "max": MAX_DRAFT_SIDE})
    cited_raw = draft.get("cited_annotation_ids")
    cited: list[int] = []
    if cited_raw is not None:
        if not isinstance(cited_raw, list):
            raise unprocessable("draft_invalid", "cited_annotation_ids 必须是批注 id 数组", {})
        for cid in cited_raw:
            if isinstance(cid, bool) or not isinstance(cid, int):
                raise unprocessable("draft_invalid", "cited_annotation_ids 元素必须是整数", {})
            if _annotation_in_folder(conn, cid, fid) is None:
                raise unprocessable(
                    "draft_invalid",
                    "引用的批注（%s）不属于该文件夹内的图片" % cid,
                    {"annotation_id": cid},
                )
            if int(cid) not in cited:
                cited.append(int(cid))
    return {"positive": positive, "negative": negative, "note": note, "cited_annotation_ids": cited}


def _validate_annotation_replies(conn: sqlite3.Connection, fid: int, replies: Any) -> list[dict[str, Any]]:
    if replies is None:
        return []
    if not isinstance(replies, list):
        raise unprocessable("draft_invalid", "annotation_replies 必须是数组", {})
    out: list[dict[str, Any]] = []
    for item in replies:
        if not isinstance(item, dict):
            raise unprocessable("draft_invalid", "annotation_replies 元素必须是对象", {})
        aid = item.get("annotation_id")
        if isinstance(aid, bool) or not isinstance(aid, int):
            raise unprocessable("draft_invalid", "annotation_replies.annotation_id 必须是整数", {})
        if _annotation_in_folder(conn, aid, fid) is None:
            raise unprocessable(
                "draft_invalid",
                "回应的批注（%s）不属于该文件夹内的图片" % aid,
                {"annotation_id": aid},
            )
        reply = item.get("reply")
        if reply is None:
            reply = ""
        if not isinstance(reply, str):
            raise unprocessable("draft_invalid", "annotation_replies.reply 必须是文本", {})
        if len(reply) > MAX_DRAFT_SIDE:
            raise unprocessable("draft_invalid", "逐条回应最长 1000 字", {"annotation_id": aid})
        out.append({"annotation_id": int(aid), "reply": reply})
    return out


# ---------------------------------------------------------------- C2
def _existing_by_token(conn: sqlite3.Connection, token: str, fid: int) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM folder_messages WHERE client_token=?", (token,)).fetchone()
    if row is None:
        return None
    if int(row["folder_id"]) != int(fid):
        raise conflict(
            "duplicate_token",
            "client_token 已用于其他文件夹的消息",
            {"message_id": int(row["id"]), "folder_id": int(row["folder_id"])},
        )
    return row


def post_message(
    conn: sqlite3.Connection,
    settings: Settings,
    fid: int,
    actor,
    body: dict[str, Any],
    *,
    origin: str = "",
) -> tuple[int, dict[str, Any]]:
    projects_svc.get_folder_row(conn, fid)
    has_draft = body.get("draft") is not None
    has_replies = body.get("annotation_replies") not in (None, [])
    if actor.kind == "bot":
        require_assistant(actor, conn, "POST /api/wb/folders/{fid}/messages")
        return _post_assistant_message(conn, fid, actor, body, has_draft, has_replies)
    if has_draft or has_replies:
        raise unprocessable("owner_cannot_attach_draft", "主人发消息不能附带草稿或批注回应", {})
    return _post_owner_message(conn, settings, fid, actor, body, origin)


def _post_assistant_message(
    conn: sqlite3.Connection,
    fid: int,
    actor,
    body: dict[str, Any],
    has_draft: bool,
    has_replies: bool,
) -> tuple[int, dict[str, Any]]:
    token = _validate_token(body.get("client_token"))
    existing = _existing_by_token(conn, token, fid)
    if existing is not None:
        drow = conn.execute(
            "SELECT * FROM folder_drafts WHERE message_id=? ORDER BY id DESC LIMIT 1", (int(existing["id"]),)
        ).fetchone()
        payload = {"message": message_dict(conn, existing), "duplicate": True}
        if drow is not None:
            payload["draft"] = draft_dict(drow)
        else:
            payload["draft"] = None
        return 200, payload
    body_text = body.get("body")
    if body_text is None:
        body_text = ""
    if not isinstance(body_text, str):
        raise unprocessable("message_too_long", "消息正文必须是文本", {})
    body_text = body_text.strip()
    if len(body_text) > MAX_BODY:
        raise unprocessable("message_too_long", "消息正文最长 4000 字", {"max": MAX_BODY})
    reply_to_id = _validate_reply_to(conn, fid, body.get("reply_to_id"))
    draft_clean = None
    if has_draft:
        draft_clean = _validate_draft_input(conn, fid, body.get("draft"))
    replies_clean = _validate_annotation_replies(conn, fid, body.get("annotation_replies")) if has_replies else []
    meta = {
        "attachments": {"image_ids": [], "annotation_ids": []},
        "annotation_replies": replies_clean,
    }
    ts = now_iso()
    try:
        with tx(conn):
            cur = conn.execute(
                """INSERT INTO folder_messages(folder_id, sender_type, sender_name, kind, body, reply_to_id,
                   meta_json, delivery_status, delivery_attempts, client_token, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(fid),
                    "assistant",
                    actor.name,
                    "text",
                    body_text,
                    reply_to_id,
                    json.dumps(meta, ensure_ascii=False),
                    "not_applicable",
                    0,
                    token,
                    ts,
                    ts,
                ),
            )
            mid = int(cur.lastrowid)
            if draft_clean is not None:
                conn.execute(
                    """INSERT INTO folder_drafts(folder_id, message_id, positive, negative, note, author, author_type,
                       cited_annotation_ids_json, status, client_token, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        int(fid),
                        mid,
                        draft_clean["positive"],
                        draft_clean["negative"],
                        draft_clean["note"],
                        actor.name,
                        "bot",
                        json.dumps(draft_clean["cited_annotation_ids"]),
                        "draft",
                        None,
                        ts,
                        ts,
                    ),
                )
    except sqlite3.IntegrityError:
        existing = _existing_by_token(conn, token, fid)
        if existing is not None:
            return 200, {"message": message_dict(conn, existing), "duplicate": True, "draft": None}
        raise
    row = conn.execute("SELECT * FROM folder_messages WHERE id=?", (mid,)).fetchone()
    draft_row = conn.execute(
        "SELECT * FROM folder_drafts WHERE message_id=? ORDER BY id DESC LIMIT 1", (mid,)
    ).fetchone()
    return 201, {
        "message": message_dict(conn, row),
        "draft": draft_dict(draft_row) if draft_row is not None else None,
    }


def _post_owner_message(
    conn: sqlite3.Connection,
    settings: Settings,
    fid: int,
    actor,
    body: dict[str, Any],
    origin: str,
) -> tuple[int, dict[str, Any]]:
    raw_body = body.get("body")
    if not isinstance(raw_body, str) or not raw_body.strip():
        raise unprocessable("message_empty", "消息不能为空", {})
    text = raw_body.strip()
    if len(text) > MAX_BODY:
        raise unprocessable("message_too_long", "消息最长 4000 字", {"max": MAX_BODY, "length": len(text)})
    token = _validate_token(body.get("client_token"))
    existing = _existing_by_token(conn, token, fid)
    if existing is not None:
        return 200, {"message": message_dict(conn, existing), "duplicate": True}
    reply_to_id = _validate_reply_to(conn, fid, body.get("reply_to_id"))
    assistant = get_chat_assistant_name(conn)
    ts = now_iso()
    try:
        with tx(conn):
            cur = conn.execute(
                """INSERT INTO folder_messages(folder_id, sender_type, sender_name, kind, body, reply_to_id,
                   meta_json, delivery_status, delivery_error_message, delivery_attempts, client_token,
                   created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(fid),
                    "owner",
                    OWNER_NAME,
                    "text",
                    text,
                    reply_to_id,
                    "{}",
                    "pending" if assistant else "not_applicable",
                    None if assistant else delivery_svc.NOT_APPLICABLE_MESSAGE,
                    0,
                    token,
                    ts,
                    ts,
                ),
            )
            mid = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        existing = _existing_by_token(conn, token, fid)
        if existing is not None:
            return 200, {"message": message_dict(conn, existing), "duplicate": True}
        raise
    row = conn.execute("SELECT * FROM folder_messages WHERE id=?", (mid,)).fetchone()
    if assistant:
        delivery_svc.deliver_for_message(
            conn, settings, message_row=row, assistant_name=assistant, origin=origin
        )
        row = conn.execute("SELECT * FROM folder_messages WHERE id=?", (mid,)).fetchone()
    return 201, {"message": message_dict(conn, row)}


# ---------------------------------------------------------------- C3
def retry_message(
    conn: sqlite3.Connection,
    settings: Settings,
    fid: int,
    mid: int,
    actor,
    *,
    origin: str = "",
) -> dict[str, Any]:
    require_owner(actor, "POST /api/wb/folders/{fid}/messages/{mid}/retry")
    projects_svc.get_folder_row(conn, fid)
    row = get_message_row(conn, fid, mid)
    if row["sender_type"] != "owner":
        raise conflict("delivery_not_retryable", "只能重试主人发出的消息", {"message_id": int(mid)})
    if row["delivery_status"] not in ("failed", "not_applicable"):
        raise conflict(
            "delivery_not_retryable",
            "该消息当前状态不可重试（%s）" % row["delivery_status"],
            {"message_id": int(mid), "delivery_status": row["delivery_status"]},
        )
    assistant = get_chat_assistant_name(conn)
    ts = now_iso()
    if not assistant:
        with tx(conn):
            conn.execute(
                """UPDATE folder_messages SET delivery_status='not_applicable', delivery_error_code=NULL,
                   delivery_error_message=?, updated_at=? WHERE id=?""",
                (delivery_svc.NOT_APPLICABLE_MESSAGE, ts, int(mid)),
            )
    else:
        delivery_svc.deliver_for_message(
            conn, settings, message_row=row, assistant_name=assistant, origin=origin
        )
    row2 = conn.execute("SELECT * FROM folder_messages WHERE id=?", (int(mid),)).fetchone()
    return {"message": message_dict(conn, row2)}


# ---------------------------------------------------------------- C4–C6 草稿
def list_drafts(
    conn: sqlite3.Connection, settings: Settings, fid: int, *, status: str | None = None
) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    if status is not None:
        if status not in DRAFT_STATUSES:
            raise unprocessable("validation_error", "status 只能是 draft/finalized/discarded", {"allowed": list(DRAFT_STATUSES)})
        rows = conn.execute(
            "SELECT * FROM folder_drafts WHERE folder_id=? AND status=? ORDER BY id DESC", (int(fid), status)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM folder_drafts WHERE folder_id=? ORDER BY id DESC", (int(fid),)
        ).fetchall()
    return {"items": [draft_dict(r) for r in rows]}


def get_draft_row(conn: sqlite3.Connection, did: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM folder_drafts WHERE id=?", (int(did),)).fetchone()
    if row is None:
        raise not_found("草稿不存在", "draft_not_found", {"draft_id": int(did)})
    return row


def _validate_draft_field(fields: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    if "positive" in fields:
        pos = fields.get("positive")
        if not isinstance(pos, str) or not pos.strip():
            raise unprocessable("draft_invalid", "提示词正文不能为空", {"field": "positive"})
        pos = pos.strip()
        if len(pos) > MAX_BODY:
            raise unprocessable("draft_invalid", "提示词正文最长 4000 字", {"field": "positive", "max": MAX_BODY})
        out["positive"] = pos
    if "negative" in fields and fields.get("negative") is not None:
        neg = fields.get("negative")
        if not isinstance(neg, str):
            raise unprocessable("draft_invalid", "负向词必须是文本", {"field": "negative"})
        if len(neg) > MAX_DRAFT_SIDE:
            raise unprocessable("draft_invalid", "负向词最长 1000 字", {"field": "negative", "max": MAX_DRAFT_SIDE})
        out["negative"] = neg
    if "note" in fields and fields.get("note") is not None:
        note = fields.get("note")
        if not isinstance(note, str):
            raise unprocessable("draft_invalid", "说明必须是文本", {"field": "note"})
        if len(note) > MAX_DRAFT_SIDE:
            raise unprocessable("draft_invalid", "说明最长 1000 字", {"field": "note", "max": MAX_DRAFT_SIDE})
        out["note"] = note
    return out


def patch_draft(
    conn: sqlite3.Connection, settings: Settings, did: int, actor, fields: dict[str, Any]
) -> dict[str, Any]:
    require_owner(actor, "PATCH /api/wb/drafts/{did}")
    row = get_draft_row(conn, did)
    if row["status"] == "finalized":
        raise conflict("draft_finalized", "已敲定的草稿不可修改", {"draft_id": int(did)})
    if row["status"] == "discarded":
        raise conflict("draft_discarded", "已废弃的草稿不可修改", {"draft_id": int(did)})
    clean = _validate_draft_field(fields or {})
    ts = now_iso()
    sets = ["editor_name=?", "edited_at=?", "updated_at=?"]
    vals: list[Any] = [OWNER_NAME, ts, ts]
    for k in ("positive", "negative", "note"):
        if k in clean:
            sets.append("%s=?" % k)
            vals.append(clean[k])
    vals.append(int(did))
    with tx(conn):
        conn.execute("UPDATE folder_drafts SET %s WHERE id=?" % ", ".join(sets), vals)
    row = conn.execute("SELECT * FROM folder_drafts WHERE id=?", (int(did),)).fetchone()
    return {"draft": draft_dict(row)}


def discard_draft(conn: sqlite3.Connection, settings: Settings, did: int, actor) -> dict[str, Any]:
    require_owner(actor, "POST /api/wb/drafts/{did}/discard")
    row = get_draft_row(conn, did)
    if row["status"] == "finalized":
        raise conflict("draft_finalized", "已敲定的草稿不可废弃", {"draft_id": int(did)})
    if row["status"] == "discarded":
        raise conflict("draft_discarded", "该草稿已废弃", {"draft_id": int(did)})
    ts = now_iso()
    with tx(conn):
        conn.execute(
            "UPDATE folder_drafts SET status='discarded', updated_at=? WHERE id=?", (ts, int(did))
        )
    row = conn.execute("SELECT * FROM folder_drafts WHERE id=?", (int(did),)).fetchone()
    return {"draft": draft_dict(row)}


# ---------------------------------------------------------------- C7–C10 敲定与版本
def finalize_draft(
    conn: sqlite3.Connection, settings: Settings, fid: int, actor, draft_id: Any
) -> dict[str, Any]:
    require_owner(actor, "POST /api/wb/folders/{fid}/finalize")
    projects_svc.get_folder_row(conn, fid)
    if draft_id is None or isinstance(draft_id, bool) or not isinstance(draft_id, int):
        raise unprocessable("validation_error", "draft_id 必填且为整数", {})
    draft = get_draft_row(conn, int(draft_id))
    if int(draft["folder_id"]) != int(fid):
        raise unprocessable(
            "draft_not_in_folder",
            "该草稿不属于当前文件夹",
            {"draft_id": int(draft_id), "folder_id": int(fid)},
        )
    if draft["status"] != "draft":
        raise conflict(
            "draft_not_draft",
            "只有草稿状态的草稿可以敲定（当前：%s）" % draft["status"],
            {"draft_id": int(draft_id), "status": draft["status"]},
        )
    ts = now_iso()
    try:
        with tx(conn):
            max_row = conn.execute(
                "SELECT COALESCE(MAX(version_no), 0) AS m FROM folder_finalized_versions WHERE folder_id=?",
                (int(fid),),
            ).fetchone()
            version_no = int(max_row["m"] or 0) + 1
            cur = conn.execute(
                """INSERT INTO folder_finalized_versions(folder_id, version_no, positive, negative, note,
                   source_draft_id, finalized_by, finalized_by_type, finalized_at, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(fid),
                    version_no,
                    draft["positive"],
                    draft["negative"] or "",
                    draft["note"] or "",
                    int(draft["id"]),
                    OWNER_NAME,
                    "owner",
                    ts,
                    ts,
                ),
            )
            vid = int(cur.lastrowid)
            conn.execute(
                "UPDATE folder_drafts SET status='finalized', finalized_version_id=?, updated_at=? WHERE id=?",
                (vid, ts, int(draft["id"])),
            )
    except sqlite3.IntegrityError:
        raise conflict("draft_not_draft", "敲定冲突：请重试", {"draft_id": int(draft_id)})
    vrow = conn.execute("SELECT * FROM folder_finalized_versions WHERE id=?", (vid,)).fetchone()
    drow = conn.execute("SELECT * FROM folder_drafts WHERE id=?", (int(draft["id"]),)).fetchone()
    return {"version": version_dict(vrow), "draft": draft_dict(drow)}


def list_versions(conn: sqlite3.Connection, settings: Settings, fid: int) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    rows = conn.execute(
        "SELECT * FROM folder_finalized_versions WHERE folder_id=? ORDER BY version_no DESC", (int(fid),)
    ).fetchall()
    return {"items": [version_dict(r) for r in rows]}


def current_version(conn: sqlite3.Connection, settings: Settings, fid: int) -> dict[str, Any]:
    projects_svc.get_folder_row(conn, fid)
    row = projects_svc.current_version_row(conn, int(fid))
    return {"version": version_dict(row) if row is not None else None}


def get_version(conn: sqlite3.Connection, settings: Settings, vid: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM folder_finalized_versions WHERE id=?", (int(vid),)).fetchone()
    if row is None:
        raise not_found("版本不存在", "version_not_found", {"version_id": int(vid)})
    return {"version": version_dict(row)}
