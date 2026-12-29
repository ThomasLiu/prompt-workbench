"""SQLite 连接、迁移与事务辅助。"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .config import Settings
from .util import now_iso

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def connect(settings: Settings) -> sqlite3.Connection:
    settings.ensure_dirs()
    # 每个请求独立连接；FastAPI 的同步依赖与同步路由可能在线程池的不同线程执行，故关闭同线程检查（连接仅在本请求内串行使用）
    conn = sqlite3.connect(str(settings.db_path), timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def get_db(settings: Settings):
    conn = connect(settings)
    try:
        yield conn
    finally:
        conn.close()


def _seed_defaults(conn: sqlite3.Connection) -> None:
    ts = now_iso()
    with tx(conn):
        for key, val in (
            ("workbench_version", {"version": "0.1.0"}),
            ("schema_seeded_at", ts),
        ):
            row = conn.execute("SELECT 1 FROM app_settings WHERE key=?", (key,)).fetchone()
            if not row:
                conn.execute(
                    "INSERT INTO app_settings(key, value_json, updated_at) VALUES (?,?,?)",
                    (key, json.dumps(val, ensure_ascii=False), ts),
                )

        auto_route_caps = {
            "modes": ["t2i", "edit"],
            "max_n": 4,
            "supports_negative": False,
            "supports_seed": False,
            "supports_refs": True,
            "max_refs": 16,
            "size_policy": "preset_or_ratio_or_wxh",
            "sizes": ["1K", "1.5K", "2K", "4K"],
            "language_hint": "zh_natural",
        }
        auto_route_schema = {
            "version": 1,
            "groups": [
                {"id": "basic", "label": "基础", "params": ["size", "n", "mode"]},
                {
                    "id": "advanced",
                    "label": "高级（展开）",
                    "collapsed": True,
                    "params": ["negative_prompt", "seed"],
                },
            ],
            "params": [
                {
                    "key": "size",
                    "label": "尺寸",
                    "type": "size",
                    "default": "1.5K",
                    "options": ["1K", "1.5K", "2K", "4K"],
                    "allow_custom": True,
                    "help": "支持预设、WxH、比例（如 16:9）；非法值由 --dry-run 校验",
                },
                {"key": "n", "label": "张数", "type": "integer", "min": 1, "max": 4, "default": 1},
                {
                    "key": "mode",
                    "label": "模式",
                    "type": "enum",
                    "options": ["t2i", "edit"],
                    "default": "t2i",
                    "help": "edit 需上传参考图",
                },
                {
                    "key": "negative_prompt",
                    "label": "负向提示",
                    "type": "textarea",
                    "default": "",
                    "show_when": {"capability": "supports_negative"},
                },
                {
                    "key": "seed",
                    "label": "随机种子",
                    "type": "integer",
                    "min": 0,
                    "max": 2147483647,
                    "nullable": True,
                    "show_when": {"capability": "supports_seed"},
                },
            ],
            "raw_passthrough": {"enabled": False, "label": "额外 JSON（合并到请求体顶层）"},
            "param_map": {"size": "--size", "mode": "--mode", "n": None},
        }
        auto_route_backend = {
            "kind": "paid_imagegen",
            "imagegen_path": "scripts/paid/imagegen.py",
            "paid_bot": "bot-12",
            "channel": "auto",
            "channel_note": "自动路由：MiniMax H3 主 → 同一 task_key 非 ok ≥3 次切 Seedream 5.5（Seedream 当前硬停时兜底不可用）",
        }
        models = [
            (
                "auto-route",
                "自动路由（MiniMax H3 → Seedream 5.5）",
                "paid_imagegen",
                1,
                1,
                "auto",
                None,
                auto_route_caps,
                auto_route_schema,
                {"size": "1.5K", "n": 1, "mode": "t2i"},
                auto_route_backend,
            ),
            (
                "seedream-readonly",
                "Seedream 5.5（只读说明，不参与生成）",
                "paid_imagegen",
                0,
                0,
                "seedream",
                "doubao-seedream-5-5-261028",
                {
                    "modes": ["t2i", "edit"],
                    "max_n": 4,
                    "supports_negative": False,
                    "supports_seed": False,
                    "supports_refs": True,
                    "max_refs": 10,
                    "size_policy": "preset_or_wxh",
                    "sizes": ["1K", "1.5K", "2K"],
                    "language_hint": "zh_natural",
                },
                {
                    "version": 1,
                    "groups": [{"id": "basic", "label": "基础", "params": ["size", "n"]}],
                    "params": [
                        {"key": "size", "label": "尺寸", "type": "size", "default": "1.5K", "options": ["1K", "1.5K", "2K"]},
                        {"key": "n", "label": "张数", "type": "integer", "min": 1, "max": 4, "default": 1},
                    ],
                    "raw_passthrough": {"enabled": False, "label": "不支持"},
                },
                {"size": "1.5K", "n": 1},
                {
                    "kind": "paid_imagegen",
                    "channel": "auto",
                    "note": "只读说明：当前 imagegen.py 无公开 --provider；自动路由以 MiniMax H3 为主、连续失败 ≥3 次切 Seedream 5.5。",
                },
            ),
        ]
        for (
            key,
            display_name,
            backend_kind,
            enabled,
            is_default,
            provider,
            model_name,
            caps,
            schema,
            defaults,
            backend,
        ) in models:
            row = conn.execute("SELECT 1 FROM model_configs WHERE key=?", (key,)).fetchone()
            if row:
                continue
            conn.execute(
                """INSERT INTO model_configs
                   (key, display_name, backend_kind, enabled, is_default, provider, model_name,
                    capabilities_json, params_schema_json, default_params_json, backend_config_json,
                    created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    key,
                    display_name,
                    backend_kind,
                    enabled,
                    is_default,
                    provider,
                    model_name,
                    json.dumps(caps, ensure_ascii=False),
                    json.dumps(schema, ensure_ascii=False),
                    json.dumps(defaults, ensure_ascii=False),
                    json.dumps(backend, ensure_ascii=False),
                    ts,
                    ts,
                ),
            )


def migrate(settings: Settings) -> list[int]:
    """按版本号顺序迁移（只前进不回退）；返回本次应用的版本号。"""
    settings.ensure_dirs()
    conn = connect(settings)
    applied: list[int] = []
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        have = {int(r["version"]) for r in conn.execute("SELECT version FROM schema_migrations")}
        files = sorted(
            (p for p in MIGRATIONS_DIR.glob("*.sql") if re.match(r"^\d+_", p.name)),
            key=lambda p: int(p.name.split("_", 1)[0]),
        )
        for p in files:
            version = int(p.name.split("_", 1)[0])
            if version in have:
                continue
            sql = p.read_text(encoding="utf-8")
            ts = now_iso()
            script = (
                "BEGIN IMMEDIATE;\n"
                + sql
                + "\nINSERT INTO schema_migrations(version, applied_at) VALUES (%d, '%s');\nCOMMIT;\n"
                % (version, ts)
            )
            try:
                conn.executescript(script)
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            applied.append(version)
        _seed_defaults(conn)
    finally:
        conn.close()
    return applied
