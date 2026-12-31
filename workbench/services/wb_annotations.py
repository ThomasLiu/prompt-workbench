"""批注服务（item 472 §4.5 E4–E7）：CRUD、几何校验、图内稳定 seq 计数器。"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from ..api.errors import ApiError, conflict, not_found, unprocessable
from ..api.actor import require_owner
from ..config import Settings
from ..db import tx
from ..util import now_iso

SHAPES = ("rect", "path")
MAX_TEXT = 500
MIN_POINTS = 2
MAX_POINTS = 500


def _image_row(conn: sqlite3.Connection, iid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(iid),)).fetchone()
    if row is None:
        raise not_found("图片不存在或已删除", "image_not_found", {"image_id": int(iid)})
    return row


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    if not math.isfinite(f):
        return None
    return f


def validate_geometry(shape: Any, geometry: Any) -> dict[str, Any]:
    if shape not in SHAPES:
        raise unprocessable(
            "annotation_geometry_invalid",
            "批注形状只能是 rect 或 path",
            {"allowed": list(SHAPES)},
        )
    if not isinstance(geometry, dict):
        raise unprocessable("annotation_geometry_invalid", "批注坐标必须是对象", {"shape": shape})
    if shape == "rect":
        vals: dict[str, float] = {}
        for key in ("x", "y", "w", "h"):
            f = _num(geometry.get(key))
            if f is None:
                raise unprocessable(
                    "annotation_geometry_invalid",
                    "矩形批注需要 x/y/w/h 数值（0–1）",
                    {"missing": key},
                )
            vals[key] = round(f, 6)
        if vals["x"] < 0 or vals["y"] < 0 or vals["x"] > 1 or vals["y"] > 1:
            raise unprocessable("annotation_geometry_invalid", "批注坐标必须在 0–1 之间", {"geometry": vals})
        if vals["w"] <= 0 or vals["h"] <= 0 or vals["w"] > 1 or vals["h"] > 1:
            raise unprocessable("annotation_geometry_invalid", "批注宽高必须在 0–1 之间且大于 0", {"geometry": vals})
        if vals["x"] + vals["w"] > 1.000001 or vals["y"] + vals["h"] > 1.000001:
            raise unprocessable("annotation_geometry_invalid", "批注超出图片范围（坐标须为 0–1 归一化）", {"geometry": vals})
        return {"x": vals["x"], "y": vals["y"], "w": vals["w"], "h": vals["h"]}
    points_raw = geometry.get("points")
    if not isinstance(points_raw, list):
        raise unprocessable("annotation_geometry_invalid", "路径批注需要 points 数组", {"shape": "path"})
    if len(points_raw) < MIN_POINTS:
        raise unprocessable("annotation_geometry_invalid", "路径批注至少需要 2 个点", {"min": MIN_POINTS})
    if len(points_raw) > MAX_POINTS:
        raise unprocessable("annotation_geometry_invalid", "路径批注最多 500 个点", {"max": MAX_POINTS})
    points: list[list[float]] = []
    for pt in points_raw:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise unprocessable("annotation_geometry_invalid", "路径点必须是 [x, y] 数组", {})
        x = _num(pt[0])
        y = _num(pt[1])
        if x is None or y is None or x < 0 or y < 0 or x > 1 or y > 1:
            raise unprocessable("annotation_geometry_invalid", "路径点坐标必须在 0–1 之间", {})
        points.append([round(x, 6), round(y, 6)])
    return {"points": points}


def validate_text(text: Any) -> str:
    if not isinstance(text, str):
        raise unprocessable("annotation_text_invalid", "批注文字不能为空", {})
    s = text.strip()
    if not s:
        raise unprocessable("annotation_text_invalid", "批注文字不能为空", {})
    if len(s) > MAX_TEXT:
        raise unprocessable(
            "annotation_text_invalid",
            "批注文字最长 500 字",
            {"length": len(s), "max": MAX_TEXT},
        )
    return s


def overlay_url_for_image(conn: sqlite3.Connection, image_id: int) -> str | None:
    row = conn.execute(
        "SELECT review_request_id FROM review_request_items WHERE image_id=? ORDER BY review_request_id DESC LIMIT 1",
        (int(image_id),),
    ).fetchone()
    if row is None:
        return None
    return "/api/wb/images/%d/overlay" % int(image_id)


def annotation_dict(conn: sqlite3.Connection, row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    try:
        geometry = json.loads(d.get("geometry_json") or "{}")
    except Exception:
        geometry = {}
    return {
        "id": int(d["id"]),
        "image_id": int(d["image_id"]),
        "seq": int(d["seq"]),
        "shape": d["shape"],
        "geometry": geometry,
        "text": d["text"],
        "author": d.get("author") or "主人",
        "author_type": d.get("author_type") or "owner",
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
        "overlay_url": overlay_url_for_image(conn, int(d["image_id"])),
    }


def annotations_for_image(conn: sqlite3.Connection, iid: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM annotations WHERE image_id=? ORDER BY seq ASC", (int(iid),)
    ).fetchall()
    return [annotation_dict(conn, r) for r in rows]


def list_for_image(conn: sqlite3.Connection, settings: Settings, iid: int) -> dict[str, Any]:
    _image_row(conn, iid)
    return {"items": annotations_for_image(conn, int(iid))}


def _next_seq(conn: sqlite3.Connection, iid: int) -> int:
    try:
        row = conn.execute(
            "UPDATE generation_items SET annotation_seq_counter = annotation_seq_counter + 1 WHERE id=? "
            "RETURNING annotation_seq_counter",
            (int(iid),),
        ).fetchone()
        if row is not None:
            return int(row[0])
    except sqlite3.OperationalError:
        pass
    cur = conn.execute(
        "SELECT annotation_seq_counter FROM generation_items WHERE id=?", (int(iid),)
    ).fetchone()
    seq = int(cur["annotation_seq_counter"] or 0) + 1
    conn.execute(
        "UPDATE generation_items SET annotation_seq_counter=? WHERE id=?", (seq, int(iid))
    )
    return seq


def create_annotation(
    conn: sqlite3.Connection, settings: Settings, iid: int, actor, body: dict[str, Any]
) -> dict[str, Any]:
    require_owner(actor, "POST /api/wb/images/{iid}/annotations")
    image = _image_row(conn, iid)
    if image["status"] != "succeeded":
        raise conflict(
            "image_not_success",
            "仅成功生成的图片可以添加批注",
            {"image_id": int(iid), "status": image["status"]},
        )
    shape = body.get("shape")
    geometry = validate_geometry(shape, body.get("geometry"))
    text = validate_text(body.get("text"))
    ts = now_iso()
    with tx(conn):
        seq = _next_seq(conn, int(iid))
        cur = conn.execute(
            """INSERT INTO annotations(image_id, seq, shape, geometry_json, text, author, author_type, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                int(iid),
                seq,
                shape,
                json.dumps(geometry, ensure_ascii=False),
                text,
                actor.name,
                "owner",
                ts,
                ts,
            ),
        )
        aid = int(cur.lastrowid)
        # 主人对「待主人看」的图加批注 → 自动转已看（AC-80）
        if image["review_state"] == "pending_owner":
            conn.execute(
                "UPDATE generation_items SET review_state='seen', review_decided_by=?, review_decided_at=? WHERE id=?",
                (actor.name, ts, int(iid)),
            )
    row = conn.execute("SELECT * FROM annotations WHERE id=?", (aid,)).fetchone()
    return {"annotation": annotation_dict(conn, row)}


def get_annotation_row(conn: sqlite3.Connection, aid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM annotations WHERE id=?", (int(aid),)).fetchone()
    if row is None:
        raise not_found("批注不存在", "annotation_not_found", {"annotation_id": int(aid)})
    return row


def patch_annotation(
    conn: sqlite3.Connection, settings: Settings, aid: int, actor, fields: dict[str, Any]
) -> dict[str, Any]:
    require_owner(actor, "PATCH /api/wb/annotations/{aid}")
    row = get_annotation_row(conn, aid)
    image = _image_row(conn, int(row["image_id"]))
    if image["status"] != "succeeded":
        raise conflict("image_not_success", "仅成功生成的图片可以编辑批注", {"image_id": int(row["image_id"])})
    sets: list[str] = []
    vals: list[Any] = []
    if "text" in fields and fields.get("text") is not None:
        sets.append("text=?")
        vals.append(validate_text(fields.get("text")))
    if "geometry" in fields and fields.get("geometry") is not None:
        geometry = validate_geometry(row["shape"], fields.get("geometry"))
        sets.append("geometry_json=?")
        vals.append(json.dumps(geometry, ensure_ascii=False))
    ts = now_iso()
    sets.append("updated_at=?")
    vals.append(ts)
    vals.append(int(aid))
    with tx(conn):
        conn.execute("UPDATE annotations SET %s WHERE id=?" % ", ".join(sets), vals)
    row2 = conn.execute("SELECT * FROM annotations WHERE id=?", (int(aid),)).fetchone()
    return {"annotation": annotation_dict(conn, row2)}


def delete_annotation(conn: sqlite3.Connection, settings: Settings, aid: int, actor) -> dict[str, Any]:
    require_owner(actor, "DELETE /api/wb/annotations/{aid}")
    get_annotation_row(conn, aid)
    with tx(conn):
        conn.execute("DELETE FROM annotations WHERE id=?", (int(aid),))
    return {"deleted": True, "id": int(aid)}
