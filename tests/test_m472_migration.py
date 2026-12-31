"""item 472 迁移 004 测试：干净库 / 旧基线库升级与回填 / 幂等 / 触发器与约束。"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from workbench.config import Settings
from workbench.db import connect, migrate

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "workbench" / "migrations"
TS = "2026-12-30T10:00:00+08:00"

NEW_TABLES = (
    "projects",
    "folders",
    "setting_change_log",
    "folder_finalized_versions",
    "folder_drafts",
    "folder_messages",
    "review_requests",
    "review_request_items",
    "annotations",
    "provider_configs",
    "generation_groups",
    "folder_generation_defaults",
    "usage_ledger",
)


def _home(tmp_path: Path, name: str) -> Path:
    home = tmp_path / name
    home.mkdir(mode=0o700)
    os.chmod(home, 0o700)
    return home


def _settings(home: Path) -> Settings:
    return Settings.load(home=home, overrides={"disable_keychain": True})


def test_migration_004_on_clean_db(tmp_path, monkeypatch):
    home = _home(tmp_path, "clean-472")
    monkeypatch.setenv("WB_HOME", str(home))
    settings = _settings(home)
    assert migrate(settings) == [1, 2, 3, 4]
    assert migrate(settings) == []
    conn = connect(settings)
    try:
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in NEW_TABLES:
            assert t in tables, t
        # 新列
        gen_cols = {r["name"] for r in conn.execute("PRAGMA table_info(generations)")}
        for c in ("group_id", "folder_id", "prompt_source", "api_params_json", "unit_price_cents", "amount_cents"):
            assert c in gen_cols
        item_cols = {r["name"] for r in conn.execute("PRAGMA table_info(generation_items)")}
        for c in ("is_good", "review_state", "finalized_at", "annotation_seq_counter"):
            assert c in item_cols
        model_cols = {r["name"] for r in conn.execute("PRAGMA table_info(model_configs)")}
        for c in ("provider_config_id", "remote_model_id", "model_source", "unit_price_cents", "price_source"):
            assert c in model_cols
        ledger_cols = {r["name"] for r in conn.execute("PRAGMA table_info(usage_ledger)")}
        assert "reconcile_error" in ledger_cols  # F06：对账错误字段
        # 种子占位模型标 placeholder
        srcs = {r["key"]: r["model_source"] for r in conn.execute("SELECT key, model_source FROM model_configs")}
        assert srcs["auto-route"] == "placeholder" and srcs["seedream-readonly"] == "placeholder"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # 不可变触发器 + 追加写
        cur = conn.execute(
            "INSERT INTO generations(prompt_id, prompt_version_id, model_config_id, model_key, model_snapshot_json,"
            " prompt_positive_snapshot, params_json, mode, requested_n, task_key, status, created_at)"
            " VALUES (NULL,NULL,1,'auto-route','{}','p','{}','t2i',1,'k','succeeded',?)",
            (TS,),
        )
        gid = cur.lastrowid
        conn.execute(
            "INSERT INTO usage_ledger(generation_id, ledger_date, model_key, model_display_snapshot, requested_n, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (gid, TS[:10], "auto-route", "自动", 1, "succeeded", TS, TS),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM usage_ledger")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE usage_ledger SET model_key='x'")
        # F05：id 也在不可变列（WHEN 补 NEW.id IS NOT OLD.id）
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE usage_ledger SET id=id+1000")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE usage_ledger SET unit_price_cents=999")
        # 仅可变列允许更新
        conn.execute("UPDATE usage_ledger SET status='partial', succeeded_n=1, amount_cents=5, uncertain_mark=1 WHERE generation_id=?", (gid,))
        # folder_finalized_versions 不可变
        conn.execute("INSERT INTO projects(name, created_at, updated_at) VALUES ('P', ?, ?)", (TS, TS))
        conn.execute("INSERT INTO folders(project_id, name, created_at, updated_at) VALUES (1,'F',?,?)", (TS, TS))
        conn.execute(
            "INSERT INTO folder_finalized_versions(folder_id, version_no, positive, finalized_at, created_at) VALUES (1,1,'p',?,?)",
            (TS, TS),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE folder_finalized_versions SET positive='x'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM folder_finalized_versions")
    finally:
        conn.close()


def test_migration_004_upgrade_from_baseline_backfills_ledger(tmp_path, monkeypatch):
    home = _home(tmp_path, "upgrade-472")
    db_path = home / "workbench.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.executescript((MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8"))
    conn.executescript((MIGRATIONS_DIR / "002_system_config.sql").read_text(encoding="utf-8"))
    conn.executescript((MIGRATIONS_DIR / "003_secret_source.sql").read_text(encoding="utf-8"))
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    conn.executemany("INSERT INTO schema_migrations VALUES (?, ?)", [(1, TS), (2, TS), (3, TS)])
    conn.execute("INSERT INTO app_settings VALUES ('quota', '{\"enabled\": true, \"daily_cny\": 1.0}', ?)", (TS,))
    conn.execute("INSERT INTO prompts(id,title,created_at,updated_at) VALUES (1,'旧提示词',?,?)", (TS, TS))
    conn.execute(
        "INSERT INTO prompt_versions(id,prompt_id,version_no,positive,negative,note,source,content_hash,created_at)"
        " VALUES (1,1,2,'旧正向','旧负向','','manual','h',?)",
        (TS,),
    )
    conn.execute("UPDATE prompts SET head_version_id=1 WHERE id=1")
    conn.execute(
        "INSERT INTO model_configs(key,display_name,backend_kind,enabled,is_default,provider,model_name,"
        "capabilities_json,params_schema_json,default_params_json,backend_config_json,secret_name,secret_source,created_at,updated_at)"
        " VALUES ('auto-route','自动路由','paid_imagegen',1,1,'auto',NULL,'{\"modes\":[\"t2i\"]}','{}','{}','{}',NULL,'external',?,?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO generations(id,prompt_id,prompt_version_id,model_config_id,model_key,model_snapshot_json,"
        "prompt_positive_snapshot,prompt_negative_snapshot,params_json,ref_upload_ids_json,mode,requested_n,task_key,status,"
        "est_cost_cny,total_cost_cny,client_token,created_at,finished_at)"
        " VALUES (1,1,1,1,'auto-route','{\"display_name\":\"自动路由\",\"provider\":\"minimax\"}','旧正向','旧负向','{}','[]','t2i',2,'wb/x','succeeded',0.2,0.1531,'legacy-tok',?,?)",
        (TS, TS),
    )
    conn.execute("INSERT INTO generation_items(id,generation_id,idx,status,cost_cny) VALUES (1,1,1,'succeeded',0.1)")
    conn.execute("INSERT INTO generation_items(id,generation_id,idx,status,cost_cny) VALUES (2,1,2,'failed',0)")
    conn.commit()
    conn.close()

    monkeypatch.setenv("WB_HOME", str(home))
    settings = _settings(home)
    assert migrate(settings) == [4]
    assert migrate(settings) == []
    conn = connect(settings)
    try:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        rows = conn.execute("SELECT * FROM usage_ledger").fetchall()
        assert len(rows) == 1
        l = dict(rows[0])
        assert l["generation_id"] == 1
        assert l["folder_id"] is None and l["group_id"] is None
        assert l["prompt_source"] == "library"
        assert l["prompt_version_key"] == "v2" and l["prompt_version_label"] == "v2" and l["prompt_version_no"] == 2
        assert l["model_key"] == "auto-route"
        assert l["model_display_snapshot"] == "自动路由"
        assert l["provider_snapshot"] == "minimax"
        assert l["initiator_type"] == "owner" and l["initiator_name"] == "主人"
        assert l["unit_price_cents"] is None
        assert l["amount_cents"] == 15  # ROUND(0.1531 * 100)
        assert l["succeeded_n"] == 1 and l["uncertain_n"] == 0
        assert l["status"] == "succeeded"
        assert l["ledger_date"] == TS[:10]
        # 旧额度配置清理
        assert conn.execute("SELECT COUNT(*) FROM app_settings WHERE key='quota'").fetchone()[0] == 0
        # 旧行保留且新列可空
        gen = dict(conn.execute("SELECT * FROM generations WHERE id=1").fetchone())
        assert gen["prompt_id"] == 1 and gen["folder_id"] is None and gen["prompt_source"] == "library"
        # 占位模型标 placeholder
        assert conn.execute("SELECT model_source FROM model_configs WHERE key='auto-route'").fetchone()[0] == "placeholder"
        # 旧行可继续被旧 API 读出（None-safe 由应用层保证；此处仅校验数据完整）
    finally:
        conn.close()


def test_migration_004_preserves_analysis_tables_and_old_prompt_library(tmp_path, monkeypatch):
    """001–003 既有表结构不丢数据；generations 重建保留自增 id 与旧行字段。"""
    home = _home(tmp_path, "upgrade-472b")
    conn = sqlite3.connect(str(home / "workbench.sqlite3"))
    conn.executescript((MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8"))
    conn.executescript((MIGRATIONS_DIR / "002_system_config.sql").read_text(encoding="utf-8"))
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    conn.executemany("INSERT INTO schema_migrations VALUES (?, ?)", [(1, TS), (2, TS)])
    conn.execute("INSERT INTO prompts(id,title,created_at,updated_at) VALUES (1,'p',?,?)", (TS, TS))
    conn.execute(
        "INSERT INTO prompt_versions(id,prompt_id,version_no,positive,source,content_hash,created_at) VALUES (1,1,1,'p','manual','h',?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO model_configs(key,display_name,backend_kind,enabled,is_default,capabilities_json,params_schema_json,"
        "default_params_json,backend_config_json,created_at,updated_at)"
        " VALUES ('m1','M','http_json',1,1,'{\"modes\":[\"t2i\"]}','{}','{}','{}',?,?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO generations(id,prompt_id,prompt_version_id,model_config_id,model_key,model_snapshot_json,"
        "prompt_positive_snapshot,params_json,mode,requested_n,task_key,status,created_at)"
        " VALUES (42,1,1,1,'m1','{}','p','{}','t2i',1,'wb/1/v1/g42','queued',?)",
        (TS,),
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("WB_HOME", str(home))
    settings = _settings(home)
    applied = migrate(settings)
    assert applied == [3, 4]
    conn = connect(settings)
    try:
        row = dict(conn.execute("SELECT * FROM generations WHERE id=42").fetchone())
        assert row["prompt_id"] == 1 and row["prompt_version_id"] == 1
        assert row["status"] == "queued"
        assert row["group_id"] is None and row["amount_cents"] is None
        # queued 旧批次回填：ledger status=queued、amount 0（旧逻辑 0）
        l = dict(conn.execute("SELECT * FROM usage_ledger WHERE generation_id=42").fetchone())
        assert l["status"] == "queued" and l["prompt_source"] == "library"
    finally:
        conn.close()
