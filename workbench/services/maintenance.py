"""维护：上传 gc（默认只预览）、导出备份、目录占用统计。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ..config import Settings
from ..db import connect, tx
from ..util import dir_size_bytes, now_iso, parse_iso, safe_join_inside, write_file_0600


def _referenced_upload_ids(conn: sqlite3.Connection) -> set[int]:
    refs: set[int] = set()
    for row in conn.execute("SELECT upload_id FROM img2prompt_runs"):
        refs.add(int(row["upload_id"]))
    for row in conn.execute("SELECT ref_upload_ids_json FROM generations"):
        try:
            ids = json.loads(row["ref_upload_ids_json"] or "[]")
        except Exception:
            ids = []
        for v in ids:
            try:
                refs.add(int(v))
            except Exception:
                continue
    return refs


def gc_preview(settings: Settings, min_age_days: int | None = None) -> dict[str, Any]:
    days = int(settings.config.get("gc_min_age_days", 30) if min_age_days is None else min_age_days)
    conn = connect(settings)
    try:
        rows = conn.execute("SELECT * FROM uploads ORDER BY id").fetchall()
        refs = _referenced_upload_ids(conn)
        from datetime import timedelta

        cutoff = (parse_iso(now_iso()) - timedelta(days=days)).isoformat(timespec="seconds")
        orphans: list[dict[str, Any]] = []
        for r in rows:
            if int(r["id"]) in refs:
                continue
            if str(r["created_at"]) >= cutoff:
                continue
            orphans.append(
                {
                    "id": int(r["id"]),
                    "sha256": r["sha256"],
                    "rel_path": r["rel_path"],
                    "bytes": int(r["bytes"]),
                    "created_at": r["created_at"],
                }
            )
        return {
            "uploads_total": len(rows),
            "orphan_count": len(orphans),
            "orphan_bytes": sum(o["bytes"] for o in orphans),
            "min_age_days": days,
            "orphans": orphans,
            "uploads_dir_bytes": dir_size_bytes(settings.uploads_dir),
            "outputs_dir_bytes": dir_size_bytes(settings.outputs_dir),
        }
    finally:
        conn.close()


def gc_apply(settings: Settings, min_age_days: int | None = None) -> dict[str, Any]:
    preview = gc_preview(settings, min_age_days=min_age_days)
    conn = connect(settings)
    deleted = 0
    freed = 0
    try:
        with tx(conn):
            for o in preview["orphans"]:
                try:
                    p = safe_join_inside(settings.home, o["rel_path"])
                    if p.is_file():
                        p.unlink()
                except (ValueError, OSError):
                    pass
                conn.execute("DELETE FROM uploads WHERE id=?", (o["id"],))
                deleted += 1
                freed += int(o["bytes"])
            if deleted:
                conn.execute(
                    "INSERT INTO audit_events(ts, entity_type, entity_id, action, detail_json) VALUES (?,?,?,?,?)",
                    (now_iso(), "upload", "gc", "upload.gc", json.dumps({"id": "gc", "count": deleted})),
                )
    finally:
        conn.close()
    preview["deleted"] = deleted
    preview["freed_bytes"] = freed
    return preview


def dir_stats(settings: Settings) -> dict[str, int]:
    db_bytes = 0
    try:
        db_bytes = settings.db_path.stat().st_size
    except OSError:
        pass
    return {
        "db_bytes": db_bytes,
        "uploads_bytes": dir_size_bytes(settings.uploads_dir),
        "outputs_bytes": dir_size_bytes(settings.outputs_dir),
    }


def export_dump(settings: Settings, out_path: str | Path) -> dict[str, Any]:
    """导出数据库可读内容（不含图片二进制、不含密钥；模型配置脱敏）。"""
    from .models import sanitize_backend_config

    conn = connect(settings)
    try:
        tables = [
            "prompts",
            "prompt_versions",
            "chat_threads",
            "chat_messages",
            "uploads",
            "img2prompt_runs",
            "model_configs",
            "capability_models",
            "generations",
            "generation_items",
            "audit_events",
            "app_settings",
            # item 472 通用工作台新表
            "projects",
            "folders",
            "setting_change_log",
            "folder_finalized_versions",
            "folder_drafts",
            "folder_messages",
            "review_requests",
            "review_request_items",
            "annotations",
            "generation_groups",
            "folder_generation_defaults",
            "usage_ledger",
            "provider_configs",
        ]
        dump: dict[str, Any] = {"exported_at": now_iso(), "tables": {}}
        for t in tables:
            rows = [dict(r) for r in conn.execute("SELECT * FROM %s ORDER BY rowid" % t)]
            if t == "model_configs":
                for r in rows:
                    try:
                        bc = json.loads(r.get("backend_config_json") or "{}")
                    except Exception:
                        bc = {}
                    clean, _names = sanitize_backend_config(bc)
                    r["backend_config_json"] = json.dumps(clean, ensure_ascii=False)
            dump["tables"][t] = rows
    finally:
        conn.close()
    out = Path(out_path).expanduser()
    write_file_0600(out, json.dumps(dump, ensure_ascii=False, indent=2).encode("utf-8"))
    return {"out": str(out), "tables": {k: len(v) for k, v in dump["tables"].items()}}
