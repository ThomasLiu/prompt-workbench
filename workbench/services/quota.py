"""工作台用量只读聚合（item 472 去限额后仅保留此部分）。

- 仅供旧 `/api/system/info` 与 `/api/reports/spend` 的 `usage` 展示；
- 不再有任何额度配置、拦截、状态或预占逻辑（AC-89 / 技术方案 §9.1）。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ..util import today_str


def _round_money(v: float) -> float:
    return round(float(v or 0), 6)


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


__all__ = ["usage_by_type"]
