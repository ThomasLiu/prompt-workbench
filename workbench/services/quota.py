"""工作台自有额度与用量账本（不读取旧付费守卫的预算/硬停状态）。

- 配置存 app_settings.quota = {enabled, daily_cny, total_cny}（默认关闭、无上限）。
- 用量只统计工作台自己的记录：generations.total_cost_cny + chat_messages.cost_cny + img2prompt_runs.cost_cny；
  「今日」按本机本地日期（+08:00 时间戳的日期前缀）。
- 用量展示、限额判断、底部栏与报表共用同一套聚合函数。
"""

from __future__ import annotations

import math
import sqlite3
from typing import Any

from ..api.errors import conflict, unprocessable
from ..db import tx
from ..util import now_iso, today_str
from .audit import audit_event, get_setting, set_setting

QUOTA_KEY = "quota"
MAX_CAP_CNY = 1_000_000_000.0
DEFAULT_QUOTA: dict[str, Any] = {"enabled": False, "daily_cny": None, "total_cny": None}


def _round_money(v: float) -> float:
    return round(float(v or 0), 6)


def _norm_cap_value(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise unprocessable("quota_invalid", "额度必须是大于 0 的数字")
    fv = float(val)
    if not math.isfinite(fv) or fv <= 0 or fv > MAX_CAP_CNY:
        raise unprocessable("quota_invalid", "额度必须是大于 0 的数字")
    return round(fv, 6)


def _normalize_stored(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_QUOTA)
    out["enabled"] = bool(raw.get("enabled", False))
    for key in ("daily_cny", "total_cny"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)) and float(val) > 0:
            out[key] = round(float(val), 6)
        else:
            out[key] = None
    return out


def get_quota_config(conn: sqlite3.Connection) -> dict[str, Any]:
    return _normalize_stored(get_setting(conn, QUOTA_KEY, None))


def update_quota_config(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise unprocessable("quota_invalid", "请求体必须是对象")
    enabled = payload.get("enabled", False)
    if not isinstance(enabled, bool):
        raise unprocessable("quota_invalid", "enabled 必须是布尔值")
    cfg = {
        "enabled": enabled,
        "daily_cny": _norm_cap_value(payload.get("daily_cny")),
        "total_cny": _norm_cap_value(payload.get("total_cny")),
    }
    with tx(conn):
        set_setting(conn, QUOTA_KEY, cfg)
        audit_event(conn, "quota", QUOTA_KEY, "quota.update", cfg)
    return cfg


def _sum_by_day(conn: sqlite3.Connection, table: str, col: str, today: str) -> tuple[float, float]:
    row = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN substr(created_at, 1, 10)=? THEN %s ELSE 0 END), 0) AS day_sum, "
        "COALESCE(SUM(%s), 0) AS total_sum FROM %s" % (col, col, table),
        (today,),
    ).fetchone()
    return _round_money(row["day_sum"]), _round_money(row["total_sum"])


def usage_by_type(conn: sqlite3.Connection) -> dict[str, dict[str, float]]:
    """统一用量聚合：按类型（generation / chat_rewrite / img2prompt）与今日/累计。"""
    today = today_str()
    gens_day, gens_total = _sum_by_day(conn, "generations", "total_cost_cny", today)
    chat_day, chat_total = _sum_by_day(conn, "chat_messages", "cost_cny", today)
    i2p_day, i2p_total = _sum_by_day(conn, "img2prompt_runs", "cost_cny", today)
    return {
        "today": {
            "total": _round_money(gens_day + chat_day + i2p_day),
            "generation": gens_day,
            "chat_rewrite": chat_day,
            "img2prompt": i2p_day,
        },
        "all_time": {
            "total": _round_money(gens_total + chat_total + i2p_total),
            "generation": gens_total,
            "chat_rewrite": chat_total,
            "img2prompt": i2p_total,
        },
    }


def pending_reserved_cny(conn: sqlite3.Connection) -> float:
    """在途生成批次预占：queued/running 批次按 max(est_cost_cny - total_cost_cny, 0) 计入限额预检。"""
    row = conn.execute(
        "SELECT COALESCE(SUM(MAX(COALESCE(est_cost_cny, 0) - COALESCE(total_cost_cny, 0), 0)), 0) AS s "
        "FROM generations WHERE status IN ('queued','running')"
    ).fetchone()
    return _round_money(row["s"])


def quota_status(conn: sqlite3.Connection) -> dict[str, Any]:
    cfg = get_quota_config(conn)
    usage = usage_by_type(conn)
    today_used = usage["today"]["total"]
    total_used = usage["all_time"]["total"]
    pending = pending_reserved_cny(conn)
    enabled = cfg["enabled"]
    daily = cfg["daily_cny"]
    total_cap = cfg["total_cny"]
    today_exceeded = daily is not None and today_used >= daily - 1e-9
    total_exceeded = total_cap is not None and total_used >= total_cap - 1e-9

    def _ratio(used: float, cap: float | None) -> float | None:
        if cap is None:
            return None
        if cap <= 0:
            return 1.0
        return used / cap

    today_ratio = _ratio(today_used, daily)
    total_ratio = _ratio(total_used, total_cap)
    near_daily = bool(enabled and daily is not None and not today_exceeded and today_ratio is not None and today_ratio >= 0.8 - 1e-9)
    near_total = bool(enabled and total_cap is not None and not total_exceeded and total_ratio is not None and total_ratio >= 0.8 - 1e-9)
    blocked_scope = None
    if enabled:
        if today_exceeded:
            blocked_scope = "daily"
        elif total_exceeded:
            blocked_scope = "total"
    return {
        "enabled": enabled,
        "daily_cny": daily,
        "total_cny": total_cap,
        "today_used_cny": today_used,
        "total_used_cny": total_used,
        "today_remaining_cny": (max(0.0, round(daily - today_used, 6)) if daily is not None else None),
        "total_remaining_cny": (max(0.0, round(total_cap - total_used, 6)) if total_cap is not None else None),
        "today_ratio": (round(today_ratio, 4) if today_ratio is not None else None),
        "total_ratio": (round(total_ratio, 4) if total_ratio is not None else None),
        "today_exceeded": bool(today_exceeded),
        "total_exceeded": bool(total_exceeded),
        "exceeded": bool(today_exceeded or total_exceeded),
        "blocked": bool(blocked_scope is not None),
        "blocked_scope": blocked_scope,
        "near_daily": near_daily,
        "near_total": near_total,
        "has_usage": bool(today_used > 0 or total_used > 0),
        "pending_cny": pending,
        "usage": usage,
        "updated_at": now_iso(),
    }


def quota_block_for_spend(conn: sqlite3.Connection, estimated_cny: float | None = None) -> dict[str, Any] | None:
    """返回超限信息（未开启或未超限时为 None）。estimated_cny=None 表示无预估：已用达到上限即拦。"""
    cfg = get_quota_config(conn)
    if not cfg["enabled"]:
        return None
    usage = usage_by_type(conn)
    pending = pending_reserved_cny(conn)
    today_recorded = usage["today"]["total"]
    total_recorded = usage["all_time"]["total"]
    today_used = _round_money(today_recorded + pending)
    total_used = _round_money(total_recorded + pending)
    est: float | None
    if estimated_cny is None:
        est = None
    else:
        try:
            est = max(0.0, float(estimated_cny))
        except Exception:
            est = 0.0
        if not math.isfinite(est):
            est = 0.0
    for scope, cap, used, recorded in (
        ("daily", cfg["daily_cny"], today_used, today_recorded),
        ("total", cfg["total_cny"], total_used, total_recorded),
    ):
        if cap is None:
            continue
        # 已用达到上限即拦（与 quota_status / 对话 / 反推口径一致）；est>0 时同时检查 已用+预估 > 上限
        hit = used >= cap - 1e-9 or (est is not None and est > 0 and used + est > cap + 1e-9)
        if hit:
            return {
                "scope": scope,
                "used": _round_money(used),
                "recorded_used": _round_money(recorded),
                "pending_cny": pending,
                "cap": cap,
                "estimated_cny": (round(est, 6) if est is not None else None),
                "used_plus_estimate_cny": _round_money(used + (est or 0.0)),
                "remaining_cny": max(0.0, round(cap - used, 6)),
            }
    return None


def check_quota_before_spend(conn: sqlite3.Connection, estimated_cny: float | None = None) -> None:
    hit = quota_block_for_spend(conn, estimated_cny)
    if not hit:
        return
    scope = hit["scope"]
    label = "今日额度已用完" if scope == "daily" else "总额度已用完"
    pending_note = ""
    if hit.get("pending_cny"):
        pending_note = "（含在途预占 ¥%.2f）" % hit["pending_cny"]
    if hit["estimated_cny"] is not None:
        msg = "%s：已用 ¥%.2f%s / 额度 ¥%.2f，本次预估 ¥%.2f。这次没有提交，也没有扣费。" % (
            label,
            hit["used"],
            pending_note,
            hit["cap"],
            hit["estimated_cny"],
        )
    else:
        msg = "%s：已用 ¥%.2f%s / 额度 ¥%.2f。这次没有提交，也没有扣费。" % (label, hit["used"], pending_note, hit["cap"])
    raise conflict("blocked_quota", msg, hit)


def describe_quota_block(details: dict[str, Any]) -> str:
    scope = details.get("scope")
    label = "今日额度已用完" if scope == "daily" else "总额度已用完"
    used = float(details.get("used") or 0)
    cap = float(details.get("cap") or 0)
    return "%s：已用 ¥%.2f / 额度 ¥%.2f。" % (label, used, cap)


__all__ = [
    "DEFAULT_QUOTA",
    "QUOTA_KEY",
    "check_quota_before_spend",
    "describe_quota_block",
    "get_quota_config",
    "pending_reserved_cny",
    "quota_block_for_spend",
    "quota_status",
    "update_quota_config",
    "usage_by_type",
]
