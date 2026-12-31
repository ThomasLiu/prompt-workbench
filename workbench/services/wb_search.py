"""全局关键词搜索 + 多维筛选（item 472 §4.7 G1；与「全部图片」共用匹配规则）。"""

from __future__ import annotations

import sqlite3
from typing import Any

from ..api.actor import Actor
from ..api.errors import unprocessable
from ..config import Settings
from . import wb_images as images_svc

FIELD_WEIGHTS = {
    "prompt_snapshot": 10,
    "annotation": 10,
    "good_note": 5,
    "review_note": 5,
    "return_note": 4,
    "model": 4,
    "provider": 3,
    "project_name": 3,
    "folder_name": 3,
    "finalized_version": 4,
    "draft": 4,
    "folder_message": 3,
}
FIELD_ORDER = (
    "prompt_snapshot",
    "annotation",
    "good_note",
    "review_note",
    "return_note",
    "model",
    "provider",
    "project_name",
    "folder_name",
    "finalized_version",
    "draft",
    "folder_message",
)


def _ci_contains(hay: Any, needle_lower: str) -> bool:
    if not isinstance(hay, str) or not hay:
        return False
    return needle_lower in hay.lower()


def _folder_context_matches(conn: sqlite3.Connection, ql: str) -> dict[int, list[str]]:
    """返回 {folder_id: [matched fields]}（仅未删文件夹/项目）。"""
    out: dict[int, list[str]] = {}
    rows = conn.execute(
        """SELECT f.id AS fid, f.name AS fname, p.name AS pname
           FROM folders f JOIN projects p ON p.id = f.project_id
           WHERE f.deleted_at IS NULL AND p.deleted_at IS NULL"""
    ).fetchall()
    for r in rows:
        fid = int(r["fid"])
        fields: list[str] = []
        if _ci_contains(r["pname"], ql):
            fields.append("project_name")
        if _ci_contains(r["fname"], ql):
            fields.append("folder_name")
        vrows = conn.execute(
            "SELECT positive, negative, note FROM folder_finalized_versions WHERE folder_id=?", (fid,)
        ).fetchall()
        for v in vrows:
            if any(_ci_contains(v[k], ql) for k in ("positive", "negative", "note")):
                fields.append("finalized_version")
                break
        drows = conn.execute(
            "SELECT positive, negative, note FROM folder_drafts WHERE folder_id=?", (fid,)
        ).fetchall()
        for d in drows:
            if any(_ci_contains(d[k], ql) for k in ("positive", "negative", "note")):
                fields.append("draft")
                break
        mrows = conn.execute("SELECT body FROM folder_messages WHERE folder_id=?", (fid,)).fetchall()
        for m in mrows:
            if _ci_contains(m["body"], ql):
                fields.append("folder_message")
                break
        if fields:
            out[fid] = fields
    return out


def _item_direct_matches(conn: sqlite3.Connection, item: sqlite3.Row, ql: str) -> list[str]:
    fields: list[str] = []
    gen = conn.execute("SELECT * FROM generations WHERE id=?", (int(item["generation_id"]),)).fetchone()
    if gen is None:
        return fields
    if _ci_contains(gen["prompt_positive_snapshot"], ql) or _ci_contains(gen["prompt_negative_snapshot"], ql):
        fields.append("prompt_snapshot")
    arows = conn.execute("SELECT text FROM annotations WHERE image_id=?", (int(item["id"]),)).fetchall()
    if any(_ci_contains(a["text"], ql) for a in arows):
        fields.append("annotation")
    if _ci_contains(item["good_note"], ql):
        fields.append("good_note")
    if _ci_contains(item["review_note"], ql):
        fields.append("review_note")
    if _ci_contains(item["review_return_note"], ql):
        fields.append("return_note")
    snap = images_svc._model_snapshot(conn, gen)
    display = str(snap.get("display_name") or gen["model_key"] or "")
    if _ci_contains(display, ql):
        fields.append("model")
    mrow = conn.execute("SELECT * FROM model_configs WHERE id=?", (int(gen["model_config_id"]),)).fetchone()
    if mrow is not None and _ci_contains(mrow["display_name"], ql):
        if "model" not in fields:
            fields.append("model")
    provider_names: list[str] = []
    if snap.get("provider_config_id") is not None:
        prow = conn.execute(
            "SELECT name FROM provider_configs WHERE id=?", (int(snap["provider_config_id"]),)
        ).fetchone()
        if prow is not None and prow["name"]:
            provider_names.append(str(prow["name"]))
    _pid, provider_label = images_svc.provider_info(conn, snap)
    provider_names.append(provider_label)
    if any(_ci_contains(pn, ql) for pn in provider_names):
        fields.append("provider")
    return fields


def match_image_ids(conn: sqlite3.Connection, q: str | None) -> dict[int, list[str]]:
    """返回 {image_id: matched_fields}（大小写不敏感、中文按字面）。"""
    if not isinstance(q, str) or not q.strip():
        return {}
    ql = q.strip().lower()
    folder_ctx = _folder_context_matches(conn, ql)
    out: dict[int, list[str]] = {}
    items = conn.execute("SELECT * FROM generation_items ORDER BY id ASC").fetchall()
    for item in items:
        iid = int(item["id"])
        fields = _item_direct_matches(conn, item, ql)
        gen = conn.execute("SELECT folder_id FROM generations WHERE id=?", (int(item["generation_id"]),)).fetchone()
        if gen is not None and gen["folder_id"] is not None:
            fid = int(gen["folder_id"])
            frow, prow = images_svc.projects_svc.folder_is_active(conn, fid)
            if frow is not None and prow is not None and fid in folder_ctx:
                for f in folder_ctx[fid]:
                    if f not in fields:
                        fields.append(f)
        if fields:
            ordered = [f for f in FIELD_ORDER if f in fields]
            out[iid] = ordered
    return out


# ---------------------------------------------------------------- 摘要
def _snippet(field: str, label: str, text: str, q: str) -> dict[str, Any]:
    ql = q.lower()
    low = text.lower()
    idx = low.find(ql)
    if idx < 0:
        start = 0
        end = min(len(text), 120)
        return {"field": field, "label": label, "text": text[start:end], "highlights": []}
    start = max(0, idx - 30)
    end = min(len(text), idx + len(q) + 50)
    snippet_text = text[start:end]
    if start > 0:
        snippet_text = "…" + snippet_text
    if end < len(text):
        snippet_text = snippet_text + "…"
    matched = text[idx : idx + len(q)]
    highlights = [matched] if matched else []
    return {"field": field, "label": label, "text": snippet_text, "highlights": highlights}


def _snippets_for(conn: sqlite3.Connection, ctx: dict[str, Any], fields: list[str], q: str) -> list[dict[str, Any]]:
    item = ctx["item"]
    gen = ctx["gen"]
    snap = ctx["snapshot"]
    sources: list[tuple[str, str, str]] = []
    if "prompt_snapshot" in fields:
        if _ci_contains(gen.get("prompt_positive_snapshot"), q.lower()):
            sources.append(("prompt_snapshot", "提示词", gen.get("prompt_positive_snapshot") or ""))
        elif _ci_contains(gen.get("prompt_negative_snapshot"), q.lower()):
            sources.append(("prompt_snapshot", "提示词负向词", gen.get("prompt_negative_snapshot") or ""))
    if "annotation" in fields:
        for a in conn.execute(
            "SELECT text FROM annotations WHERE image_id=? ORDER BY seq ASC", (int(item["id"]),)
        ).fetchall():
            if _ci_contains(a["text"], q.lower()):
                sources.append(("annotation", "批注", a["text"] or ""))
                break
    if "good_note" in fields:
        sources.append(("good_note", "不错备注", item.get("good_note") or ""))
    if "review_note" in fields:
        sources.append(("review_note", "审阅说明", item.get("review_note") or ""))
    if "return_note" in fields:
        sources.append(("return_note", "退回意见", item.get("review_return_note") or ""))
    if "model" in fields:
        sources.append(("model", "模型", str(snap.get("display_name") or gen.get("model_key") or "")))
    if "provider" in fields:
        _pid, label = images_svc.provider_info(conn, snap)
        provider_text = label
        if snap.get("provider_config_id") is not None:
            prow = conn.execute(
                "SELECT name FROM provider_configs WHERE id=?", (int(snap["provider_config_id"]),)
            ).fetchone()
            if prow is not None and _ci_contains(prow["name"], q.lower()):
                provider_text = str(prow["name"])
        sources.append(("provider", "服务商", provider_text))
    folder = ctx.get("folder")
    project = ctx.get("project")
    if "project_name" in fields and project is not None:
        sources.append(("project_name", "项目", project.get("name") or ""))
    if "folder_name" in fields and folder is not None:
        sources.append(("folder_name", "文件夹", folder.get("name") or ""))
    if "finalized_version" in fields and folder is not None:
        for v in conn.execute(
            "SELECT positive, negative, note FROM folder_finalized_versions WHERE folder_id=?", (int(folder["id"]),)
        ).fetchall():
            for k in ("positive", "negative", "note"):
                if _ci_contains(v[k], q.lower()):
                    sources.append(("finalized_version", "定稿版本", v[k] or ""))
                    break
            else:
                continue
            break
    if "draft" in fields and folder is not None:
        for d in conn.execute(
            "SELECT positive, negative, note FROM folder_drafts WHERE folder_id=?", (int(folder["id"]),)
        ).fetchall():
            for k in ("positive", "negative", "note"):
                if _ci_contains(d[k], q.lower()):
                    sources.append(("draft", "草稿", d[k] or ""))
                    break
            else:
                continue
            break
    if "folder_message" in fields and folder is not None:
        for m in conn.execute(
            "SELECT body FROM folder_messages WHERE folder_id=? ORDER BY id ASC", (int(folder["id"]),)
        ).fetchall():
            if _ci_contains(m["body"], q.lower()):
                sources.append(("folder_message", "对话消息", m["body"] or ""))
                break
    snippets: list[dict[str, Any]] = []
    for field, label, text in sources:
        snippets.append(_snippet(field, label, text, q))
        if len(snippets) >= 2:
            break
    return snippets


def search(conn: sqlite3.Connection, settings: Settings, query: dict[str, Any], actor: Actor | None = None) -> dict[str, Any]:
    q = query.get("q")
    q = q.strip() if isinstance(q, str) else ""
    matched = match_image_ids(conn, q) if q else {}
    filters = dict(query)
    filters["q"] = None
    where_sql, params = images_svc._filters_for(conn, filters, include_tag=True, include_q=False)
    sort = query.get("sort")
    if sort is None or sort == "":
        sort = "relevance" if q else "created_desc"
    if sort not in ("relevance", "created_desc", "created_asc"):
        raise unprocessable("validation_error", "sort 只能是 relevance / created_desc / created_asc", {"sort": sort})
    if q:
        if matched:
            ids = list(matched.keys())
            rows = conn.execute(
                "SELECT i.*" + images_svc._FROM_SQL + " WHERE " + where_sql + " AND i.id IN (%s)"
                % ",".join("?" for _ in ids),
                params + ids,
            ).fetchall()
        else:
            rows = []
    else:
        rows = conn.execute(
            "SELECT i.*" + images_svc._FROM_SQL + " WHERE " + where_sql, params
        ).fetchall()
    items_full: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        ctx = images_svc.item_context(conn, row)
        card = images_svc.image_card_from_context(conn, ctx, actor)
        fields = matched.get(int(row["id"]), []) if q else []
        card["matched_fields"] = fields
        card["snippets"] = _snippets_for(conn, ctx, fields, q) if q else []
        score = sum(FIELD_WEIGHTS.get(f, 0) for f in fields)
        items_full.append((card, {"score": score, "generated_at": card.get("generated_at") or "", "id": int(row["id"])}))

    def _key(pair: tuple[dict[str, Any], dict[str, Any]]):
        card, meta = pair
        if sort == "relevance" and q:
            return (-meta["score"], _desc(meta["generated_at"]), -meta["id"])
        if sort == "created_asc":
            return (meta["generated_at"], meta["id"])
        return (_desc(meta["generated_at"]), -meta["id"])

    items_full.sort(key=_key)
    total = len(items_full)
    limit, offset = images_svc._paging(query)
    page = items_full[offset : offset + limit]
    items = [c for c, _m in page]
    facets = images_svc.compute_facets(conn, {**query, "q": q}, include_q=True)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
        "q": q,
        "facets": facets,
    }


def _desc(text: str) -> tuple[int, ...]:
    # 生成时间倒序：对 ISO 字符串按字符码取反实现降序
    return tuple(-ord(c) for c in str(text))


__all__ = ["match_image_ids", "search"]
