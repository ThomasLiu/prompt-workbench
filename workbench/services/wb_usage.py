"""使用流水与五维核算（item 472 §4.8 H1–H2、§8.3）：流水同步、查询、汇总。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db import tx
from ..util import now_iso, truncate

AMOUNT_KINDS_FAILED = ("failed", "canceled")


def _loads(text: Any, default: Any) -> Any:
    try:
        return json.loads(text or "")
    except Exception:
        return default


def _snapshot_display(snapshot: dict[str, Any], model_key: str, conn: sqlite3.Connection, model_config_id: int | None) -> tuple[str, str | None]:
    display = snapshot.get("display_name")
    provider = snapshot.get("provider")
    if display is None and model_config_id is not None:
        mrow = conn.execute("SELECT display_name, provider FROM model_configs WHERE id=?", (int(model_config_id),)).fetchone()
        if mrow is not None:
            display = display or mrow["display_name"]
            provider = provider or mrow["provider"]
    return str(display or model_key), (str(provider) if provider is not None else None)


def _prompt_version_fields(conn: sqlite3.Connection, g: dict[str, Any]) -> tuple[str, str, int | None]:
    source = g.get("prompt_source") or "library"
    no = g.get("finalized_version_no")
    if source == "finalized":
        if no is None and g.get("finalized_version_id") is not None:
            vrow = conn.execute(
                "SELECT version_no FROM folder_finalized_versions WHERE id=?", (int(g["finalized_version_id"]),)
            ).fetchone()
            if vrow is not None:
                no = int(vrow["version_no"])
        label = "v%d" % int(no) if no is not None else ""
        return (label, label, (int(no) if no is not None else None))
    if source == "bot_draft":
        return ("bot_draft", "bot 草稿", None)
    pvid = g.get("prompt_version_id")
    if pvid is not None:
        vrow = conn.execute("SELECT version_no FROM prompt_versions WHERE id=?", (int(pvid),)).fetchone()
        if vrow is not None:
            label = "v%d" % int(vrow["version_no"])
            return (label, label, int(vrow["version_no"]))
    return ("", "提示词库", None)


def _derive_ledger_state(
    gen: dict[str, Any],
    items: list[sqlite3.Row | dict],
    *,
    unit_price_cents: int | None,
    prompt_source: str,
    total_cost_cny: float,
    now: str,
) -> dict[str, Any]:
    statuses = [i["status"] for i in items]
    succ = sum(1 for s in statuses if s == "succeeded")
    unc = sum(1 for s in statuses if s == "uncertain")
    failed = sum(1 for s in statuses if s == "failed")
    canceled = sum(1 for s in statuses if s == "canceled")
    in_flight = [s for s in statuses if s in ("queued", "running")]
    if in_flight:
        status = "running" if (("running" in in_flight) or gen.get("status") == "running" or gen.get("started_at")) else "queued"
        amount: int | None = 0 if unit_price_cents is not None else None
        return {
            "status": status,
            "succeeded_n": succ,
            "uncertain_n": unc,
            "amount_cents": amount,
            "uncertain_mark": 1 if unc > 0 else 0,
            "finished_at": None,
        }
    if succ > 0 and unc == 0 and failed == 0 and canceled == 0:
        status = "succeeded"
    elif succ > 0:
        status = "partial"
    elif unc > 0:
        status = "uncertain"
    elif canceled > 0 and failed == 0:
        status = "canceled"
    else:
        status = "failed"
    mark = 1 if unc > 0 else 0
    finished_at = gen.get("finished_at") or now
    if unit_price_cents is None and prompt_source == "library":
        # 旧提示词库批次：保留旧 total_cost_cny 换算为分（迁移回填同口径）
        if status in ("failed", "canceled"):
            amount = 0
        else:
            amount = int(round(float(total_cost_cny or 0) * 100))
    elif unit_price_cents is None:
        if status in ("failed", "canceled"):
            amount = 0
            mark = 0
        else:
            amount = None  # 未计价（无单价记录）
    else:
        if status == "succeeded":
            amount = int(unit_price_cents) * succ
            mark = 0
        elif status == "partial":
            amount = int(unit_price_cents) * (succ + unc)
            mark = 1 if unc > 0 else 0
        elif status == "uncertain":
            amount = int(unit_price_cents) * unc
            mark = 1
        else:
            amount = 0
            mark = 0
    return {
        "status": status,
        "succeeded_n": succ,
        "uncertain_n": unc,
        "amount_cents": amount,
        "uncertain_mark": mark,
        "finished_at": finished_at,
    }


def _insert_ledger_row(conn: sqlite3.Connection, gen: dict[str, Any], items: list[sqlite3.Row | dict]) -> int:
    g = gen
    ts = now_iso()
    folder_id = g.get("folder_id")
    project_id = None
    project_name = ""
    folder_name = ""
    if folder_id is not None:
        frow = conn.execute("SELECT * FROM folders WHERE id=?", (int(folder_id),)).fetchone()
        if frow is not None:
            folder_name = str(frow["name"] or "")
            project_id = int(frow["project_id"])
            prow = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if prow is not None:
                project_name = str(prow["name"] or "")
    created_at = str(g.get("created_at") or ts)
    ledger_date = created_at[:10] if len(created_at) >= 10 else ts[:10]
    prompt_source = g.get("prompt_source") or "library"
    version_key, version_label, version_no = _prompt_version_fields(conn, g)
    snapshot = _loads(g.get("model_snapshot_json"), {})
    if not isinstance(snapshot, dict):
        snapshot = {}
    model_display, provider_snapshot = _snapshot_display(
        snapshot, str(g.get("model_key") or ""), conn, g.get("model_config_id")
    )
    unit = g.get("unit_price_cents")
    if unit is not None:
        unit = int(unit)
    state = _derive_ledger_state(
        g,
        items,
        unit_price_cents=unit,
        prompt_source=prompt_source,
        total_cost_cny=float(g.get("total_cost_cny") or 0),
        now=ts,
    )
    cur = conn.execute(
        """INSERT INTO usage_ledger
           (generation_id, group_id, folder_id, project_id, project_name_snapshot, folder_name_snapshot,
            ledger_date, prompt_source, prompt_version_key, prompt_version_label, prompt_version_no,
            model_key, model_display_snapshot, provider_snapshot, initiator_type, initiator_name,
            origin_type, source_image_id, requested_n, succeeded_n, uncertain_n,
            unit_price_cents, amount_cents, uncertain_mark, status, finished_at, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            int(g["id"]),
            int(g["group_id"]) if g.get("group_id") is not None else None,
            int(folder_id) if folder_id is not None else None,
            project_id,
            project_name,
            folder_name,
            ledger_date,
            prompt_source,
            version_key,
            version_label,
            version_no,
            str(g.get("model_key") or ""),
            model_display,
            provider_snapshot,
            g.get("initiator_type") or "owner",
            g.get("initiator_name") or "主人",
            g.get("origin_type") or "first",
            int(g["source_image_id"]) if g.get("source_image_id") is not None else None,
            int(g.get("requested_n") or 1),
            state["succeeded_n"],
            state["uncertain_n"],
            unit,
            state["amount_cents"],
            1 if state["uncertain_mark"] else 0,
            state["status"],
            state["finished_at"],
            created_at,
            ts,
        ),
    )
    return int(cur.lastrowid)


def insert_ledger_row(conn: sqlite3.Connection, gid: int) -> None:
    """在调用方事务内补插流水行（无则插；有则跳过）。"""
    gen = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if gen is None:
        return
    existing = conn.execute("SELECT id FROM usage_ledger WHERE generation_id=?", (int(gid),)).fetchone()
    if existing is not None:
        return
    items = conn.execute(
        "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (int(gid),)
    ).fetchall()
    _insert_ledger_row(conn, dict(gen), items)


def ledger_ensure_row(conn: sqlite3.Connection, gid: int) -> None:
    """确认批次有流水行（无则补插；旧提示词库流程也纳入使用历史）。"""
    existing = conn.execute("SELECT id FROM usage_ledger WHERE generation_id=?", (int(gid),)).fetchone()
    if existing is not None:
        return
    with tx(conn):
        insert_ledger_row(conn, gid)


def ledger_sync_batch(conn: sqlite3.Connection, gid: int) -> None:
    """批次终态/进度同步到流水（只更新可变列）；调用方负责事务。"""
    gen = conn.execute("SELECT * FROM generations WHERE id=?", (int(gid),)).fetchone()
    if gen is None:
        return
    items = conn.execute(
        "SELECT * FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (int(gid),)
    ).fetchall()
    led = conn.execute("SELECT * FROM usage_ledger WHERE generation_id=?", (int(gid),)).fetchone()
    if led is None:
        _insert_ledger_row(conn, dict(gen), items)
        return
    l = dict(led)
    unit = l.get("unit_price_cents")
    prompt_source = str(l.get("prompt_source") or "library")
    state = _derive_ledger_state(
        dict(gen),
        items,
        unit_price_cents=(int(unit) if unit is not None else None),
        prompt_source=prompt_source,
        total_cost_cny=float(gen["total_cost_cny"] or 0),
        now=now_iso(),
    )
    if unit is None and prompt_source == "library":
        # 旧批次迁移行已回填 amount；同步时保持一致
        pass
    conn.execute(
        """UPDATE usage_ledger SET status=?, succeeded_n=?, uncertain_n=?, amount_cents=?,
           uncertain_mark=?, finished_at=?, updated_at=?, reconcile_error=NULL WHERE generation_id=?""",
        (
            state["status"],
            state["succeeded_n"],
            state["uncertain_n"],
            state["amount_cents"],
            1 if state["uncertain_mark"] else 0,
            state["finished_at"],
            now_iso(),
            int(gid),
        ),
    )
    conn.execute("UPDATE generations SET amount_cents=? WHERE id=?", (state["amount_cents"], int(gid)))


def mark_reconcile_error(
    conn: sqlite3.Connection, gid: int, exc: BaseException, *, source: str = "", settings: Any = None
) -> str:
    """F06：对账失败可发现——写 usage_ledger.reconcile_error（有行时）+ audit_events + ERROR 日志。"""
    msg = truncate("%s: %s" % (type(exc).__name__, exc), 300)
    try:
        conn.execute(
            "UPDATE usage_ledger SET reconcile_error=?, updated_at=? WHERE generation_id=?",
            (msg, now_iso(), int(gid)),
        )
    except Exception:
        pass
    try:
        conn.execute(
            "INSERT INTO audit_events(ts, entity_type, entity_id, action, detail_json) VALUES (?,?,?,?,?)",
            (
                now_iso(),
                "usage_ledger",
                str(int(gid)),
                "ledger.reconcile_error",
                json.dumps({"generation_id": int(gid), "reason": msg, "source": source}, ensure_ascii=False),
            ),
        )
    except Exception:
        pass
    if settings is not None:
        try:
            settings.log("ledger_reconcile_error generation_id=%d source=%s error=%s" % (int(gid), source, msg), level=40)
        except Exception:
            pass
    return msg


def safe_ledger_sync(
    conn: sqlite3.Connection, gid: int, *, source: str = "", settings: Any = None
) -> bool:
    """同步流水；失败不静默吞错：落 reconcile_error 字段 + audit_events + ERROR 日志，下次同步自动清除。"""
    try:
        ledger_sync_batch(conn, gid)
        return True
    except Exception as exc:  # noqa: BLE001
        mark_reconcile_error(conn, gid, exc, source=source, settings=settings)
        return False


# ---------------------------------------------------------------- 查询
def _where(filters: dict[str, Any]) -> tuple[str, list[Any]]:
    where = ["1=1"]
    params: list[Any] = []
    if filters.get("project") is not None:
        where.append("l.project_id=?")
        params.append(int(filters["project"]))
    if filters.get("folder") is not None:
        where.append("l.folder_id=?")
        params.append(int(filters["folder"]))
    if filters.get("model"):
        where.append("l.model_key=?")
        params.append(str(filters["model"]))
    if filters.get("by"):
        where.append("l.initiator_name=?")
        params.append(str(filters["by"]))
    if filters.get("from"):
        where.append("l.ledger_date >= ?")
        params.append(str(filters["from"])[:10])
    if filters.get("to"):
        where.append("l.ledger_date <= ?")
        params.append(str(filters["to"])[:10])
    if filters.get("status"):
        where.append("l.status=?")
        params.append(str(filters["status"]))
    if filters.get("group") is not None:
        where.append("l.group_id=?")
        params.append(int(filters["group"]))
    return " AND ".join(where), params


def _ledger_amount_kind(status: str, amount_cents: int | None) -> str:
    if amount_cents is None:
        if status in AMOUNT_KINDS_FAILED:
            return "failed_zero"
        return "unpriced"
    if amount_cents == 0 and status in AMOUNT_KINDS_FAILED:
        return "failed_zero"
    return "priced"


def _display_names(conn: sqlite3.Connection, l: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """当前名称优先；文件夹/项目已删时回退快照名。"""
    folder_id = l.get("folder_id")
    project_id = l.get("project_id")
    if folder_id is None:
        return None, None
    frow = conn.execute("SELECT * FROM folders WHERE id=?", (int(folder_id),)).fetchone()
    prow = conn.execute("SELECT * FROM projects WHERE id=?", (int(project_id),)).fetchone() if project_id is not None else None
    folder_active = frow is not None and frow["deleted_at"] is None
    project_active = prow is not None and prow["deleted_at"] is None
    folder_obj: dict[str, Any] | None
    if folder_active and project_active:
        folder_obj = {"id": int(folder_id), "name": frow["name"]}
    else:
        folder_obj = {"id": int(folder_id), "name": l.get("folder_name_snapshot") or (frow["name"] if frow is not None else "")}
    if project_id is None:
        project_obj = None
    elif project_active:
        project_obj = {"id": int(project_id), "name": prow["name"]}
    else:
        project_obj = {"id": int(project_id), "name": l.get("project_name_snapshot") or (prow["name"] if prow is not None else "")}
    return project_obj, folder_obj


def ledger_row_to_dict(conn: sqlite3.Connection, row: sqlite3.Row | dict) -> dict[str, Any]:
    l = dict(row)
    project_obj, folder_obj = _display_names(conn, l)
    gid = int(l["generation_id"])
    group_id = int(l["group_id"]) if l.get("group_id") is not None else None
    amount = l.get("amount_cents")
    unit = l.get("unit_price_cents")
    img_rows = conn.execute(
        "SELECT id FROM generation_items WHERE generation_id=? ORDER BY idx ASC", (gid,)
    ).fetchall()
    image_ids = [int(r["id"]) for r in img_rows]
    return {
        "id": int(l["id"]),
        "generation_id": gid,
        "group_id": group_id,
        "folder_id": int(l["folder_id"]) if l.get("folder_id") is not None else None,
        "project_id": int(l["project_id"]) if l.get("project_id") is not None else None,
        "project": project_obj,
        "folder": folder_obj,
        "date": l["ledger_date"],
        "created_at": l["created_at"],
        "finished_at": l.get("finished_at"),
        "initiator": {"type": l.get("initiator_type") or "owner", "name": l.get("initiator_name") or "主人"},
        "model_key": l["model_key"],
        "model_display_name": l.get("model_display_snapshot") or l["model_key"],
        "provider": l.get("provider_snapshot"),
        "prompt": {
            "source": l.get("prompt_source") or "library",
            "version_key": l.get("prompt_version_key") or "",
            "version_label": l.get("prompt_version_label") or "",
            "version_no": l.get("prompt_version_no"),
        },
        "origin_type": l.get("origin_type") or "first",
        "source_image_id": l.get("source_image_id"),
        "requested_n": int(l.get("requested_n") or 0),
        "succeeded_n": int(l.get("succeeded_n") or 0),
        "uncertain_n": int(l.get("uncertain_n") or 0),
        "unit_price_cents": int(unit) if unit is not None else None,
        "amount_cents": int(amount) if amount is not None else None,
        "amount_kind": _ledger_amount_kind(str(l.get("status") or ""), int(amount) if amount is not None else None),
        "uncertain_mark": bool(l.get("uncertain_mark")),
        "status": l.get("status"),
        "image_ids": image_ids,
        "first_image_id": (image_ids[0] if image_ids else None),
        "reconcile_error": l.get("reconcile_error"),
        "links": {
            "generation_url": "/api/wb/generations/%d" % gid,
            "group_url": ("/api/wb/generation-groups/%d" % group_id) if group_id is not None else None,
        },
    }


def list_ledger(conn: sqlite3.Connection, filters: dict[str, Any], *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    where_sql, params = _where(filters)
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
    total = int(
        conn.execute("SELECT COUNT(*) AS c FROM usage_ledger l WHERE " + where_sql, params).fetchone()["c"]
    )
    rows = conn.execute(
        "SELECT l.* FROM usage_ledger l WHERE " + where_sql + " ORDER BY l.created_at DESC, l.id DESC LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    items = [ledger_row_to_dict(conn, r) for r in rows]
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


def _new_group(key: str, label: str, **extra: Any) -> dict[str, Any]:
    g = {
        "key": key,
        "label": label,
        "rows": 0,
        "requested_n": 0,
        "succeeded_n": 0,
        "unpriced_n": 0,
        "amount_cents": 0,
        "amount_cny": "0.00",
        "unpriced_rows": 0,
        "uncertain_cents": 0,
        "failed_n": 0,
        "uncertain_rows": 0,
    }
    g.update(extra)
    return g


def _accumulate(g: dict[str, Any], l: dict[str, Any]) -> None:
    g["rows"] += 1
    req = int(l.get("requested_n") or 0)
    succ = int(l.get("succeeded_n") or 0)
    unc = int(l.get("uncertain_n") or 0)
    g["requested_n"] += req
    g["succeeded_n"] += succ
    if str(l.get("status") or "") == "failed":
        g["failed_n"] += 1
    if l.get("uncertain_mark"):
        g["uncertain_rows"] += 1
    amount = l.get("amount_cents")
    if amount is None:
        g["unpriced_rows"] += 1
        g["unpriced_n"] += succ + unc
    else:
        g["amount_cents"] += int(amount)
        if l.get("uncertain_mark"):
            g["uncertain_cents"] += int(amount)


def _finish_group(g: dict[str, Any]) -> dict[str, Any]:
    g["amount_cny"] = "%.2f" % (int(g["amount_cents"]) / 100.0)
    return g


def _dimension_labels(conn: sqlite3.Connection, l: dict[str, Any]) -> dict[str, tuple[str, str, dict[str, Any]]]:
    project_obj, folder_obj = _display_names(conn, l)
    folder_name = folder_obj["name"] if folder_obj is not None else "未归类"
    project_name = project_obj["name"] if project_obj is not None else "未归类"
    version_label = l.get("prompt_version_label") or ("v%s" % l["prompt_version_no"] if l.get("prompt_version_no") else "提示词库")
    d: dict[str, tuple[str, str, dict[str, Any]]] = {}
    d["by_model"] = (str(l["model_key"]), str(l.get("model_display_snapshot") or l["model_key"]), {})
    d["by_prompt_version"] = (
        "%s:%s" % (l["folder_id"] if l.get("folder_id") is not None else "none", l.get("prompt_version_key") or ""),
        "%s · %s" % (folder_name, version_label),
        {},
    )
    d["by_project_folder"] = (
        "%s:%s"
        % (
            l["project_id"] if l.get("project_id") is not None else "none",
            l["folder_id"] if l.get("folder_id") is not None else "none",
        ),
        ("%s / %s" % (project_name, folder_name)) if l.get("folder_id") is not None else "未归类",
        {},
    )
    d["by_initiator"] = (
        str(l.get("initiator_name") or "主人"),
        str(l.get("initiator_name") or "主人"),
        {"type": l.get("initiator_type") or "owner"},
    )
    d["by_date"] = (str(l.get("ledger_date") or ""), str(l.get("ledger_date") or ""), {})
    return d


def usage_summary(conn: sqlite3.Connection, filters: dict[str, Any]) -> dict[str, Any]:
    where_sql, params = _where(filters)
    rows = conn.execute(
        "SELECT l.* FROM usage_ledger l WHERE " + where_sql + " ORDER BY l.created_at ASC, l.id ASC", params
    ).fetchall()
    dims = ("by_model", "by_prompt_version", "by_project_folder", "by_initiator", "by_date")
    buckets: dict[str, dict[str, dict[str, Any]]] = {d: {} for d in dims}
    totals = _new_group("*", "合计")
    for r in rows:
        l = dict(r)
        _accumulate(totals, l)
        labels = _dimension_labels(conn, l)
        for dim, (key, label, extra) in labels.items():
            b = buckets[dim]
            if key not in b:
                b[key] = _new_group(key, label, **extra)
            _accumulate(b[key], l)
    out: dict[str, Any] = {
        "filters": {
            "project": filters.get("project"),
            "folder": filters.get("folder"),
            "model": filters.get("model"),
            "by": filters.get("by"),
            "from": filters.get("from"),
            "to": filters.get("to"),
            "status": filters.get("status"),
        },
        "totals": _finish_group(totals),
    }
    for dim in dims:
        groups = [_finish_group(g) for g in buckets[dim].values()]
        if dim == "by_date":
            groups.sort(key=lambda g: g["key"])
        else:
            groups.sort(key=lambda g: (-int(g["amount_cents"]), g["key"]))
        out[dim] = groups
    return out
