"""审计流水与 app_settings 辅助。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..util import now_iso

# 只允许元数据键（id/哈希/金额/退出码等），避免误把 prompt 正文写进审计
_ALLOWED_DETAIL_KEYS = {
    "id",
    "ids",
    "prompt_id",
    "version_id",
    "version_no",
    "version_count",
    "parent_version_id",
    "from_head",
    "to_version_id",
    "generation_id",
    "item_id",
    "item_ids",
    "thread_id",
    "message_id",
    "adopted_version_id",
    "model_key",
    "model_config_id",
    "exit_code",
    "cost_cny",
    "est_cost_cny",
    "total_cost_cny",
    "sha256",
    "content_hash",
    "call_id",
    "source",
    "source_ref_id",
    "status",
    "action",
    "n",
    "run_id",
    "upload_id",
    "reason",
    "enabled",
    "field",
    "fields",
    "secret_names",
    "secret_name",
    "capability",
    "backend_kind",
    "ok",
    "scope",
    "used",
    "cap",
    "estimated_cny",
    "daily_cny",
    "total_cny",
    # item 472 通用工作台元数据键
    "actor",
    "actor_type",
    "bot",
    "folder_id",
    "project_id",
    "image_id",
    "draft_id",
    "version_id",
    "review_request_id",
    "annotation_id",
    "grant_mode",
    "unit_price_cents",
    "amount_cents",
    "succeeded_n",
    "requested_n",
    "provider_config_id",
}


def _clean_detail(detail: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (detail or {}).items():
        if k not in _ALLOWED_DETAIL_KEYS:
            continue
        if isinstance(v, str) and len(v) > 200:
            v = v[:200]
        out[k] = v
    return out


def audit_event(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: Any,
    action: str,
    detail: dict[str, Any] | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO audit_events(ts, entity_type, entity_id, action, detail_json) VALUES (?,?,?,?,?)",
        (now_iso(), str(entity_type), str(entity_id), str(action), json.dumps(_clean_detail(detail), ensure_ascii=False)),
    )
    return int(cur.lastrowid)


def get_setting(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value_json FROM app_settings WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value_json"])
    except Exception:
        return default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO app_settings(key, value_json, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
        (key, json.dumps(value, ensure_ascii=False), now_iso()),
    )
