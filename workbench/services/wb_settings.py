"""本机设置服务（item 472 §4.2）：对话助手 / 定稿授权读写、授权判定、设置变更历史。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..api.errors import ApiError, unprocessable
from ..db import tx
from ..util import now_iso
from .audit import get_setting, set_setting

SETTING_CHAT_ASSISTANT = "wb_chat_assistant"
SETTING_FINALIZE_GRANTS = "wb_finalize_grants"
SETTING_LAST_SELECTION = "workbench_last_generation_selection"
OWNER_ACTOR = "主人"
GRANT_MODES = ("none", "list", "all")


def _validate_display_name(name: Any, code: str = "name_invalid", what: str = "名称") -> str:
    if not isinstance(name, str):
        raise unprocessable(code, "%s不能为空" % what, {})
    s = name.strip()
    if not s:
        raise unprocessable(code, "%s不能为空" % what, {})
    if len(s) > 50:
        raise unprocessable(code, "%s最长 50 个字" % what, {"length": len(s), "max": 50})
    if any(ord(c) < 32 for c in s):
        raise unprocessable(code, "%s不能包含控制字符" % what, {})
    return s


def get_chat_assistant(conn: sqlite3.Connection) -> dict[str, Any]:
    raw = get_setting(conn, SETTING_CHAT_ASSISTANT, None)
    if isinstance(raw, dict):
        name = raw.get("name")
        if isinstance(name, str) and name.strip():
            return {
                "name": name.strip(),
                "updated_at": raw.get("updated_at"),
                "updated_by": raw.get("updated_by") or OWNER_ACTOR,
            }
    return {"name": None, "updated_at": None, "updated_by": None}


def chat_assistant_name(conn: sqlite3.Connection) -> str | None:
    return get_chat_assistant(conn).get("name")


def set_chat_assistant(conn: sqlite3.Connection, name: Any) -> dict[str, Any]:
    new_name = _validate_display_name(name, "name_invalid", "对话助手名称")
    old = get_chat_assistant(conn)
    old_name = old.get("name")
    ts = now_iso()
    changed = old_name != new_name
    if changed:
        with tx(conn):
            set_setting(
                conn,
                SETTING_CHAT_ASSISTANT,
                {"name": new_name, "updated_at": ts, "updated_by": OWNER_ACTOR},
            )
            _log_change(
                conn,
                "chat_assistant",
                "set_assistant",
                new_name,
                {"from": old_name, "to": new_name},
                ts,
            )
    return {"chat_assistant": get_chat_assistant(conn), "changed": changed}


def get_finalize_grants(conn: sqlite3.Connection) -> dict[str, Any]:
    raw = get_setting(conn, SETTING_FINALIZE_GRANTS, None)
    if not isinstance(raw, dict):
        raw = {}
    mode = raw.get("mode") if raw.get("mode") in GRANT_MODES else "none"
    bots_raw = raw.get("bots")
    bots: list[str] = []
    if isinstance(bots_raw, list):
        for b in bots_raw:
            if isinstance(b, str) and b.strip() and b.strip() not in bots:
                bots.append(b.strip())
    return {
        "mode": mode,
        "bots": bots,
        "updated_at": raw.get("updated_at"),
        "updated_by": raw.get("updated_by") or OWNER_ACTOR,
    }


def effective_bots(grants: dict[str, Any]) -> list[str]:
    mode = grants.get("mode") or "none"
    if mode == "list":
        return list(grants.get("bots") or [])
    if mode == "all":
        return ["*"]
    return []


def _validate_bot_list(bots: Any) -> list[str]:
    if not isinstance(bots, list):
        raise unprocessable("invalid_bot_name", "bots 必须是 bot 名称数组", {})
    out: list[str] = []
    for item in bots:
        if not isinstance(item, str):
            raise unprocessable("invalid_bot_name", "bot 名称必须是 1–50 个字符", {})
        s = item.strip()
        if not s or len(s) > 50 or any(ord(c) < 32 for c in s):
            raise unprocessable(
                "invalid_bot_name",
                "bot 名称非法：需为 1–50 个字符、不含控制字符",
                {"value": item},
            )
        if s not in out:
            out.append(s)
    return out


def set_finalize_grants(conn: sqlite3.Connection, mode: Any, bots: Any = None) -> dict[str, Any]:
    if mode not in GRANT_MODES:
        raise unprocessable("validation_error", "mode 只能是 none / list / all", {"allowed": list(GRANT_MODES)})
    current = get_finalize_grants(conn)
    old_mode = current["mode"]
    old_bots = list(current["bots"])
    if bots is None:
        new_bots = old_bots
    else:
        new_bots = _validate_bot_list(bots)
    ts = now_iso()
    actions: list[tuple[str, str, dict[str, Any]]] = []
    if mode != old_mode:
        if mode == "all":
            actions.append(("grant_all", "全部 bot", {"from": old_mode, "to": "all"}))
        elif old_mode == "all":
            actions.append(("revoke_all", "全部 bot", {"from": "all", "to": mode}))
        if mode == "none":
            actions.append(("set_mode_none", "全部 bot", {"from": old_mode, "to": "none"}))
    added = [b for b in new_bots if b not in old_bots]
    removed = [b for b in old_bots if b not in new_bots]
    for b in added:
        actions.append(("grant_bot", b, {"bot": b}))
    for b in removed:
        actions.append(("revoke_bot", b, {"bot": b}))
    changed = mode != old_mode or new_bots != old_bots
    if changed:
        with tx(conn):
            set_setting(
                conn,
                SETTING_FINALIZE_GRANTS,
                {"mode": mode, "bots": new_bots, "updated_at": ts, "updated_by": OWNER_ACTOR},
            )
            for action, subject, detail in actions:
                _log_change(conn, "finalize_grants", action, subject, detail, ts)
    grants = get_finalize_grants(conn)
    grants["effective_bots"] = effective_bots(grants)
    return {"finalize_grants": grants, "changed": changed}


def _log_change(
    conn: sqlite3.Connection,
    setting_key: str,
    action: str,
    subject: str,
    detail: dict[str, Any],
    ts: str,
) -> None:
    conn.execute(
        "INSERT INTO setting_change_log(setting_key, action, subject, detail_json, actor, created_at) VALUES (?,?,?,?,?,?)",
        (setting_key, action, subject or "", json.dumps(detail or {}, ensure_ascii=False), OWNER_ACTOR, ts),
    )


def list_history(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    try:
        limit = int(limit)
    except Exception:
        limit = 50
    limit = max(1, min(limit, 200))
    rows = conn.execute(
        "SELECT * FROM setting_change_log ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            detail = json.loads(r["detail_json"] or "{}")
        except Exception:
            detail = {}
        out.append(
            {
                "id": int(r["id"]),
                "setting_key": r["setting_key"],
                "action": r["action"],
                "subject": r["subject"],
                "detail": detail,
                "actor": r["actor"],
                "created_at": r["created_at"],
            }
        )
    return out


def bot_suggestions(conn: sqlite3.Connection) -> list[str]:
    names: list[str] = []
    assistant = chat_assistant_name(conn)
    if assistant and assistant not in names:
        names.append(assistant)
    queries = (
        "SELECT DISTINCT initiator_name AS n FROM usage_ledger WHERE initiator_type='bot' AND initiator_name <> ''",
        "SELECT DISTINCT initiator_name AS n FROM generation_groups WHERE initiator_type='bot' AND initiator_name <> ''",
    )
    for q in queries:
        try:
            for r in conn.execute(q).fetchall():
                n = str(r["n"] or "").strip()
                if n and n not in names and n != OWNER_ACTOR:
                    names.append(n)
        except sqlite3.Error:
            continue
    return names


def get_settings_payload(conn: sqlite3.Connection, history_limit: int = 50) -> dict[str, Any]:
    grants = get_finalize_grants(conn)
    grants["effective_bots"] = effective_bots(grants)
    grants.pop("changed", None)
    return {
        "chat_assistant": get_chat_assistant(conn),
        "finalize_grants": grants,
        "bot_suggestions": bot_suggestions(conn),
        "history": list_history(conn, limit=history_limit),
    }


__all__ = [
    "SETTING_CHAT_ASSISTANT",
    "SETTING_FINALIZE_GRANTS",
    "SETTING_LAST_SELECTION",
    "bot_suggestions",
    "chat_assistant_name",
    "effective_bots",
    "get_chat_assistant",
    "get_finalize_grants",
    "get_settings_payload",
    "list_history",
    "set_chat_assistant",
    "set_finalize_grants",
]
