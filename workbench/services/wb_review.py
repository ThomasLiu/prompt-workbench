"""评审请求（item 472 §4.5 E8–E11）：结构化 payload、叠加预览图落盘、对话消息联动与投递。"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import uuid
from typing import Any

from ..api.actor import OWNER_NAME, get_chat_assistant_name, require_owner
from ..api.errors import ApiError, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..util import (
    MIME_EXT,
    image_dimensions,
    now_iso,
    safe_join_inside,
    sha256_bytes,
    sniff_image_mime,
    write_file_0600,
)
from . import assistant_delivery as delivery_svc
from . import wb_annotations as anno_svc
from . import wb_chat as chat_svc
from . import wb_images as images_svc
from . import wb_projects as projects_svc

ALLOWED_OVERLAY_MIME = {"image/png", "image/jpeg", "image/webp"}
MAX_IMAGES = 12


def _loads(text: Any, default: Any) -> Any:
    try:
        return json.loads(text or "")
    except Exception:
        return default


def _decode_overlay(entry: dict[str, Any], settings: Settings) -> dict[str, Any]:
    raw = entry.get("overlay_preview_png_base64")
    if not isinstance(raw, str) or not raw.strip():
        raise unprocessable("overlay_preview_required", "每张图都需要提供叠加预览图（overlay_preview_png_base64）", {})
    s = raw.strip()
    if s.startswith("data:"):
        if "," not in s:
            raise unprocessable("overlay_preview_invalid", "叠加预览图 data URL 格式非法", {})
        s = s.split(",", 1)[1]
    try:
        data = base64.b64decode(s, validate=True)
    except Exception:
        try:
            data = base64.b64decode(s)
        except Exception:
            raise unprocessable("overlay_preview_invalid", "叠加预览图不是合法 base64", {})
    if not data:
        raise unprocessable("overlay_preview_invalid", "叠加预览图为空", {})
    max_bytes = int(settings.config.get("overlay_max_bytes", 10 * 1024 * 1024) or (10 * 1024 * 1024))
    if len(data) > max_bytes:
        raise unprocessable(
            "overlay_too_large",
            "叠加预览图超过大小上限（%d MB）" % (max_bytes // (1024 * 1024)),
            {"bytes": len(data), "max_bytes": max_bytes},
        )
    mime = sniff_image_mime(data)
    if mime not in ALLOWED_OVERLAY_MIME:
        raise unprocessable("overlay_preview_invalid", "叠加预览图必须是 PNG/JPEG/WebP", {"allowed": sorted(ALLOWED_OVERLAY_MIME)})
    w = entry.get("overlay_width")
    h = entry.get("overlay_height")
    if not isinstance(w, int) or isinstance(w, bool) or w <= 0:
        w = None
    if not isinstance(h, int) or isinstance(h, bool) or h <= 0:
        h = None
    if w is None or h is None:
        dw, dh = image_dimensions(data, mime)
        w = w or dw
        h = h or dh
    return {"data": data, "mime": mime, "width": w, "height": h, "sha256": sha256_bytes(data)}


def _image_entry(conn: sqlite3.Connection, entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise unprocessable("validation_error", "images 元素必须是对象", {})
    iid = entry.get("image_id")
    if isinstance(iid, bool) or not isinstance(iid, int):
        raise unprocessable("validation_error", "image_id 必须是整数", {})
    row = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(iid),)).fetchone()
    if row is None:
        raise not_found("图片不存在或已删除", "image_not_found", {"image_id": int(iid)})
    if row["status"] != "succeeded":
        raise unprocessable(
            "image_not_success",
            "只能对成功生成的图片发起评审请求（图片 %d 状态：%s）" % (int(iid), row["status"]),
            {"image_id": int(iid), "status": row["status"]},
        )
    aids_raw = entry.get("annotation_ids")
    if not isinstance(aids_raw, list) or not aids_raw:
        raise unprocessable("no_annotations_selected", "请至少为该图片选择 1 条批注", {"image_id": int(iid)})
    aids: list[int] = []
    for a in aids_raw:
        if isinstance(a, bool) or not isinstance(a, int):
            raise unprocessable("annotation_not_in_image", "annotation_ids 元素必须是整数", {"image_id": int(iid)})
        arow = conn.execute(
            "SELECT * FROM annotations WHERE id=? AND image_id=?", (int(a), int(iid))
        ).fetchone()
        if arow is None:
            raise unprocessable(
                "annotation_not_in_image",
                "批注 %s 不属于图片 %d" % (a, int(iid)),
                {"image_id": int(iid), "annotation_id": int(a)},
            )
        if int(a) not in aids:
            aids.append(int(a))
    return {"image_id": int(iid), "item": dict(row), "annotation_ids": aids}


def _build_review_image(
    conn: sqlite3.Connection,
    entry: dict[str, Any],
    *,
    seq: int,
    rrid: int,
    overlay: dict[str, Any],
) -> dict[str, Any]:
    iid = int(entry["image_id"])
    ctx = images_svc.item_context(conn, entry["item"])
    gen = ctx["gen"]
    snap = ctx["snapshot"]
    p_info = images_svc.prompt_info(conn, gen)
    provider_id, _provider_name = images_svc.provider_info(conn, snap)
    project_d, folder_d = None, None
    if ctx.get("folder") is not None and ctx.get("project") is not None:
        project_d = {"id": int(ctx["project"]["id"]), "name": ctx["project"]["name"]}
        folder_d = {"id": int(ctx["folder"]["id"]), "name": ctx["folder"]["name"]}
        direct_url = projects_svc.image_direct_url(project_d["id"], folder_d["id"], iid)
    else:
        direct_url = "/i/%d" % iid
    ap = images_svc.api_params_detail(conn, gen, snap)
    annotations = []
    rows = conn.execute(
        "SELECT * FROM annotations WHERE image_id=? AND id IN (%s) ORDER BY seq ASC"
        % ",".join("?" for _ in entry["annotation_ids"]),
        [int(iid)] + [int(a) for a in entry["annotation_ids"]],
    ).fetchall()
    for a in rows:
        annotations.append(
            {
                "id": int(a["id"]),
                "seq": int(a["seq"]),
                "shape": a["shape"],
                "geometry": _loads(a["geometry_json"], {}),
                "text": a["text"],
                "author": a["author"] or OWNER_NAME,
                "created_at": a["created_at"],
            }
        )
    model_name = snap.get("model_name")
    return {
        "seq": int(seq),
        "image_id": iid,
        "direct_url": direct_url,
        "image_url": "/api/wb/images/%d/file" % iid,
        "overlay_url": "/api/wb/review-requests/%d/items/%d/overlay" % (int(rrid), int(seq)),
        "overlay": {"sha256": overlay["sha256"], "width": overlay["width"], "height": overlay["height"]},
        "project": project_d,
        "folder": folder_d,
        "prompt": {
            "source": p_info["source"],
            "version_no": p_info["version_no"],
            "label": p_info["label"],
            "owner_finalized": p_info["owner_finalized"],
            "positive": p_info["positive"],
            "negative": p_info["negative"],
        },
        "model": {
            "key": gen.get("model_key"),
            "display_name": snap.get("display_name") or gen.get("model_key"),
            "model_name": model_name,
            "provider": provider_id,
        },
        "api_params": {"recorded": ap["recorded"], "not_recorded": ap["not_recorded"]},
        "generated_at": ctx["item"].get("finished_at") or gen.get("created_at"),
        "annotations": annotations,
    }


def create_review_request(
    conn: sqlite3.Connection,
    settings: Settings,
    actor,
    body: dict[str, Any],
    *,
    origin: str = "",
) -> dict[str, Any]:
    require_owner(actor, "POST /api/wb/review-requests")
    raw_images = body.get("images")
    if not isinstance(raw_images, list) or not raw_images:
        raise unprocessable("no_images", "请至少选择 1 张图片", {})
    if len(raw_images) > MAX_IMAGES:
        raise unprocessable("validation_error", "一次最多选择 %d 张图片" % MAX_IMAGES, {"count": len(raw_images), "max": MAX_IMAGES})
    entries: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    overlays: list[dict[str, Any]] = []
    total_annotations = 0
    for raw in raw_images:
        entry = _image_entry(conn, raw)
        if entry["image_id"] in seen_ids:
            raise unprocessable("duplicate_image", "同一张图片只能出现一次", {"image_id": entry["image_id"]})
        seen_ids.add(entry["image_id"])
        ov = _decode_overlay(raw if isinstance(raw, dict) else {}, settings)
        entries.append(entry)
        overlays.append(ov)
        total_annotations += len(entry["annotation_ids"])
    # 落点文件夹：显式给出须未删；省略则取第一张已归类图片所在文件夹（O3）
    folder_id = body.get("folder_id")
    if folder_id is not None:
        if isinstance(folder_id, bool) or not isinstance(folder_id, int):
            raise unprocessable("validation_error", "folder_id 必须是整数", {})
        projects_svc.get_folder_row(conn, int(folder_id))
        fid = int(folder_id)
    else:
        fid = None
        for entry in entries:
            gen = conn.execute(
                "SELECT folder_id FROM generations WHERE id=?", (int(entry["item"]["generation_id"]),)
            ).fetchone()
            if gen is not None and gen["folder_id"] is not None:
                frow, _prow = projects_svc.folder_is_active(conn, int(gen["folder_id"]))
                if frow is not None:
                    fid = int(gen["folder_id"])
                    break
        if fid is None:
            raise unprocessable(
                "no_categorized_image",
                "这些图片都未归类，没有可发送的对话。请先把图片归入文件夹。",
                {},
            )
    assistant = get_chat_assistant_name(conn)
    ts = now_iso()
    image_count = len(entries)
    body_text = "已选择 %d 张图、%d 条批注，请优化提示词" % (image_count, total_annotations)
    image_ids = [e["image_id"] for e in entries]
    annotation_ids: list[int] = []
    for e in entries:
        for a in e["annotation_ids"]:
            if a not in annotation_ids:
                annotation_ids.append(a)
    meta = {"attachments": {"image_ids": image_ids, "annotation_ids": annotation_ids}, "annotation_replies": []}
    payloads: list[dict[str, Any]] = []
    with tx(conn):
        cur = conn.execute(
            """INSERT INTO folder_messages(folder_id, sender_type, sender_name, kind, body, meta_json,
               delivery_status, delivery_error_message, delivery_attempts, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                fid,
                "owner",
                OWNER_NAME,
                "review_request",
                body_text,
                json.dumps(meta, ensure_ascii=False),
                "pending" if assistant else "not_applicable",
                None if assistant else delivery_svc.NOT_APPLICABLE_MESSAGE,
                0,
                ts,
                ts,
            ),
        )
        mid = int(cur.lastrowid)
        cur = conn.execute(
            """INSERT INTO review_requests(folder_id, message_id, created_by, image_count, annotation_count, payload_json, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (fid, mid, OWNER_NAME, image_count, total_annotations, "{}", ts),
        )
        rrid = int(cur.lastrowid)
        conn.execute("UPDATE folder_messages SET review_request_id=? WHERE id=?", (rrid, mid))
        for seq, (entry, ov) in enumerate(zip(entries, overlays), start=1):
            payload = _build_review_image(conn, entry, seq=seq, rrid=rrid, overlay=ov)
            ext = MIME_EXT.get(ov["mime"], "png")
            rel = "overlays/%d/%d-%s.%s" % (rrid, int(entry["image_id"]), uuid.uuid4().hex[:8], ext)
            target = settings.home / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(str(settings.home / "overlays"), 0o700)
                os.chmod(str(target.parent), 0o700)
            except OSError:
                pass
            write_file_0600(target, ov["data"])
            conn.execute(
                """INSERT INTO review_request_items(review_request_id, image_id, seq, overlay_rel_path, overlay_sha256,
                   overlay_mime, overlay_bytes, overlay_width, overlay_height, payload_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    rrid,
                    int(entry["image_id"]),
                    seq,
                    rel,
                    ov["sha256"],
                    ov["mime"],
                    len(ov["data"]),
                    ov["width"],
                    ov["height"],
                    json.dumps(payload, ensure_ascii=False),
                    ts,
                ),
            )
            payloads.append(payload)
        conn.execute(
            "UPDATE review_requests SET payload_json=? WHERE id=?",
            (json.dumps({"version": 1, "created_at": ts, "images": payloads}, ensure_ascii=False), rrid),
        )
    msg_row = conn.execute("SELECT * FROM folder_messages WHERE id=?", (mid,)).fetchone()
    if assistant:
        delivery_svc.deliver_for_message(
            conn, settings, message_row=msg_row, assistant_name=assistant, origin=origin
        )
        msg_row = conn.execute("SELECT * FROM folder_messages WHERE id=?", (mid,)).fetchone()
    return {
        "review_request": {
            "id": rrid,
            "folder_id": fid,
            "message_id": mid,
            "image_count": image_count,
            "annotation_count": total_annotations,
            "created_at": ts,
        },
        "message": chat_svc.message_dict(conn, msg_row),
    }


def _get_review_request_row(conn: sqlite3.Connection, rrid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM review_requests WHERE id=?", (int(rrid),)).fetchone()
    if row is None:
        raise not_found("评审请求不存在", "review_request_not_found", {"review_request_id": int(rrid)})
    return row


def get_review_request(conn: sqlite3.Connection, settings: Settings, rrid: int) -> dict[str, Any]:
    row = _get_review_request_row(conn, rrid)
    items = conn.execute(
        "SELECT * FROM review_request_items WHERE review_request_id=? ORDER BY seq ASC", (int(rrid),)
    ).fetchall()
    images = [_loads(it["payload_json"], {}) for it in items]
    return {
        "review_request": {
            "id": int(row["id"]),
            "folder_id": int(row["folder_id"]),
            "message_id": int(row["message_id"]),
            "image_count": int(row["image_count"]),
            "annotation_count": int(row["annotation_count"]),
            "created_at": row["created_at"],
            "images": images,
        }
    }


def _overlay_response(settings: Settings, item_row: sqlite3.Row):
    from fastapi.responses import FileResponse

    try:
        path = safe_join_inside(settings.home, str(item_row["overlay_rel_path"]))
    except ValueError:
        raise ApiError(400, "invalid_path", "叠加预览图路径越界")
    if not path.is_file():
        raise not_found("叠加预览图不存在", "overlay_not_found", {})
    return FileResponse(
        str(path),
        media_type=str(item_row["overlay_mime"] or "image/png"),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


def overlay_response_by_item(conn: sqlite3.Connection, settings: Settings, rrid: int, seq: int):
    _get_review_request_row(conn, rrid)
    row = conn.execute(
        "SELECT * FROM review_request_items WHERE review_request_id=? AND seq=?", (int(rrid), int(seq))
    ).fetchone()
    if row is None:
        raise not_found("叠加预览图不存在", "overlay_not_found", {"review_request_id": int(rrid), "seq": int(seq)})
    return _overlay_response(settings, row)


def overlay_response_for_image(
    conn: sqlite3.Connection, settings: Settings, iid: int, review_request_id: int | None = None
):
    images_svc.get_item_row(conn, iid)
    if review_request_id is not None:
        row = conn.execute(
            "SELECT * FROM review_request_items WHERE review_request_id=? AND image_id=?",
            (int(review_request_id), int(iid)),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM review_request_items WHERE image_id=? ORDER BY review_request_id DESC LIMIT 1",
            (int(iid),),
        ).fetchone()
    if row is None:
        raise not_found("叠加预览图不存在", "overlay_not_found", {"image_id": int(iid)})
    return _overlay_response(settings, row)
