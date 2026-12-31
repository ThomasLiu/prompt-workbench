"""服务商与模型服务（item 472 §4.9 I1–I12，§7）：CRUD、密钥、测试/拉取、候选缓存、入库、启停、重测。"""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from ..api.errors import ApiError, conflict, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..secrets import (
    SecretStoreError,
    SecretStoreUnavailableError,
    SecretValidationError,
    secret_delete,
    secret_get,
    secret_set,
    secret_status,
    validate_secret_value,
)
from ..util import now_iso, redact
from . import models as models_svc
from . import provider_adapters as adapters
from .audit import audit_event

SECRET_SOURCES = ("file", "keychain")


def _loads(text: Any, default: Any) -> Any:
    try:
        return json.loads(text or "")
    except Exception:
        return default


def _timeout(settings: Settings) -> float:
    try:
        v = float(settings.config.get("provider_http_timeout_s", 30.0) or 30.0)
    except Exception:
        v = 30.0
    return v if v > 0 else 30.0


# ================================================================ 序列化
def _provider_row(conn: sqlite3.Connection, pid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM provider_configs WHERE id=?", (int(pid),)).fetchone()
    if row is None:
        raise not_found("服务商不存在", "provider_not_found", {"provider_id": int(pid)})
    return row


def _secret_block(settings: Settings, prow: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(prow)
    configured = False
    masked_tail = None
    try:
        st = secret_status(settings.secrets, d["secret_name"], d.get("secret_source") or "file")
        configured = bool(st.configured)
        masked_tail = st.masked_tail if st.configured else None
    except (SecretStoreError, SecretStoreUnavailableError):
        configured = False
        masked_tail = None
    return {"configured": configured, "masked_tail": masked_tail, "secret_source": d.get("secret_source") or "file"}


def provider_dict(conn: sqlite3.Connection, settings: Settings, prow: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(prow)
    last_test = None
    if d.get("last_test_json"):
        lt = _loads(d["last_test_json"], None)
        if isinstance(lt, dict):
            last_test = {
                "at": d.get("last_test_at"),
                "ok": bool(lt.get("ok")),
                "status": lt.get("status"),
                "detail": lt.get("detail") or {},
            }
            if lt.get("error"):
                last_test["error"] = lt.get("error")
    last_pull = None
    if d.get("last_pull_json"):
        lp = _loads(d["last_pull_json"], None)
        if isinstance(lp, dict):
            last_pull = {
                "at": d.get("last_pull_at") or lp.get("pulled_at"),
                "ok": bool(lp.get("ok")),
                "count": len(lp.get("candidates") or []),
                "source": lp.get("source"),
            }
            if lp.get("error"):
                last_pull["error"] = lp.get("error")
    return {
        "id": int(d["id"]),
        "template": d["template"],
        "name": d["name"],
        "base_url": d["base_url"],
        "fetch_mode": d["fetch_mode"],
        "enabled": bool(d["enabled"]),
        "secret": _secret_block(settings, d),
        "last_test": last_test,
        "last_pull": last_pull,
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def _provider_label(template: str) -> str:
    t = adapters.TEMPLATE_BY_ID.get(template)
    return str(t["label"]) if t else template


def model_summary(conn: sqlite3.Connection, settings: Settings, row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    model = models_svc.parse_model_row(d, secrets=settings.secrets)
    provider_name = d.get("provider")
    if d.get("provider_config_id") is not None:
        prow = conn.execute(
            "SELECT template, name FROM provider_configs WHERE id=?", (int(d["provider_config_id"]),)
        ).fetchone()
        if prow is not None:
            provider_name = _provider_label(str(prow["template"]))
    unit = d.get("unit_price_cents")
    unit = int(unit) if unit is not None else None
    return {
        "key": d["key"],
        "display_name": model["display_name"],
        "backend_kind": d.get("backend_kind"),
        "provider": d.get("provider"),
        "provider_name": provider_name,
        "model_name": d.get("model_name"),
        "model_source": d.get("model_source") or "manual",
        "capabilities": model.get("capabilities") or {},
        "unit_price_cents": unit,
        "price_source": d.get("price_source"),
        "price_display": ("¥%.2f / 张" % (unit / 100.0)) if unit is not None else "无单价记录",
        "enabled": bool(d.get("enabled")),
        "secret_configured": model.get("secret_configured"),
        "provider_config_id": d.get("provider_config_id"),
        "remote_model_id": d.get("remote_model_id"),
        "last_test": model.get("last_test"),
    }


# ================================================================ I1 / I2
def list_templates() -> dict[str, Any]:
    return adapters.list_templates()


def list_providers(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM provider_configs ORDER BY id ASC").fetchall()
    return {"providers": [provider_dict(conn, settings, r) for r in rows]}


# ================================================================ 测试 / 拉取
def _secret_value(settings: Settings, prow: sqlite3.Row | dict) -> str:
    d = dict(prow)
    try:
        return secret_get(settings.secrets, d["secret_name"], d.get("secret_source") or "file") or ""
    except (SecretStoreError, SecretStoreUnavailableError):
        return ""


def _stored_test(test: dict[str, Any]) -> dict[str, Any]:
    out = {
        "ok": bool(test.get("ok")),
        "status": test.get("status"),
        "detail": test.get("detail") or {},
    }
    if test.get("error"):
        out["error"] = test["error"]
    return out


def _store_test(conn: sqlite3.Connection, pid: int, test: dict[str, Any]) -> None:
    with tx(conn):
        conn.execute(
            "UPDATE provider_configs SET last_test_at=?, last_test_json=?, updated_at=? WHERE id=?",
            (
                test.get("tested_at") or now_iso(),
                json.dumps(_stored_test(test), ensure_ascii=False),
                now_iso(),
                int(pid),
            ),
        )


def _run_test(conn: sqlite3.Connection, settings: Settings, prow: sqlite3.Row) -> dict[str, Any]:
    key = _secret_value(settings, prow)
    test = adapters.probe(str(prow["template"]), str(prow["base_url"]), key, timeout_s=_timeout(settings))
    _store_test(conn, int(prow["id"]), test)
    return test


def _imported_map(conn: sqlite3.Connection, pid: int) -> dict[str, str]:
    rows = conn.execute(
        "SELECT remote_model_id, key FROM model_configs WHERE provider_config_id=? AND remote_model_id IS NOT NULL",
        (int(pid),),
    ).fetchall()
    return {str(r["remote_model_id"]): str(r["key"]) for r in rows}


def _run_pull(conn: sqlite3.Connection, settings: Settings, prow: sqlite3.Row) -> dict[str, Any]:
    pid = int(prow["id"])
    template = str(prow["template"])
    base_url = str(prow["base_url"])
    key = _secret_value(settings, prow)
    timeout = _timeout(settings)
    imported = _imported_map(conn, pid)
    ts = now_iso()
    if template in ("volcengine", "minimax"):
        test = adapters.probe(template, base_url, key, timeout_s=timeout)
        _store_test(conn, pid, test)
        if test.get("status") == "failed":
            pull: dict[str, Any] = {
                "ok": False,
                "source": "builtin",
                "candidates": [],
                "test": test,
                "pulled_at": ts,
                "error": test.get("error") or {"code": "provider_test_failed", "message": "服务商测试未通过"},
            }
        else:
            cands = adapters.builtin_candidates(template, imported)
            pull = {
                "ok": True,
                "source": "builtin",
                "candidates": cands,
                "test": test,
                "pulled_at": ts,
            }
    else:
        test, entries = adapters.fetch_auto_models(template, base_url, key, timeout_s=timeout)
        _store_test(conn, pid, test)
        if test.get("status") == "failed":
            pull = {
                "ok": False,
                "source": "auto",
                "candidates": [],
                "test": test,
                "pulled_at": ts,
                "error": test.get("error") or {"code": "provider_test_failed", "message": "拉取失败"},
            }
        else:
            cands = []
            for entry in entries:
                rid = str(entry["id"])
                meta = entry if isinstance(entry, dict) else None
                cands.append(
                    adapters.normalize_candidate(
                        template,
                        rid,
                        display_name=(meta or {}).get("display_name") or (meta or {}).get("name"),
                        metadata=meta,
                        imported_map=imported,
                    )
                )
            pull = {
                "ok": True,
                "source": "auto",
                "candidates": cands,
                "test": test,
                "pulled_at": ts,
            }
    stored = {k: v for k, v in pull.items() if k not in ("candidates",)}
    stored["candidates"] = pull.get("candidates") or []
    with tx(conn):
        conn.execute(
            "UPDATE provider_configs SET last_pull_at=?, last_pull_json=?, updated_at=? WHERE id=?",
            (
                pull.get("pulled_at") or ts,
                json.dumps(stored, ensure_ascii=False),
                now_iso(),
                pid,
            ),
        )
    return pull


# ================================================================ I3
def _write_secret(conn: sqlite3.Connection, settings: Settings, name: str, value: Any, source: str = "file"):
    try:
        raw = validate_secret_value(value)
    except SecretValidationError as e:
        raise unprocessable("secret_invalid", str(e), {"field": "api_key"})
    try:
        st = secret_set(settings.secrets, name, raw, source)
    except SecretValidationError as e:
        raise unprocessable("secret_invalid", str(e), {"field": "api_key"})
    except SecretStoreUnavailableError as e:
        raise conflict("secret_keychain_unavailable", str(e), {"secret_name": name})
    except SecretStoreError as e:
        raise conflict("secret_store_untrusted", str(e), {"secret_name": name})
    return st


def create_provider(conn: sqlite3.Connection, settings: Settings, body: dict[str, Any]) -> dict[str, Any]:
    template = body.get("template")
    if template not in adapters.TEMPLATE_BY_ID:
        raise unprocessable(
            "validation_error",
            "template 非法（可选 volcengine / minimax / openai_compat）",
            {"allowed": list(adapters.TEMPLATE_BY_ID.keys())},
        )
    tinfo = adapters.TEMPLATE_BY_ID[template]
    name = body.get("name")
    if name is None or (isinstance(name, str) and not name.strip()):
        name = str(tinfo["label"])
    if not isinstance(name, str):
        raise unprocessable("name_invalid", "服务商名称不能为空", {})
    name = name.strip()
    if not name or len(name) > 50:
        raise unprocessable("name_invalid", "服务商名称需为 1–50 个字符", {"length": len(name)})
    base_url = body.get("base_url")
    if base_url is None or (isinstance(base_url, str) and not base_url.strip()):
        base_url = tinfo.get("default_base_url")
    if not isinstance(base_url, str) or not base_url.strip().startswith(("http://", "https://")):
        raise unprocessable("base_url_required", "请填写 http(s) base URL", {"field": "base_url"})
    base_url = base_url.strip().rstrip("/")
    api_key = body.get("api_key")
    if not isinstance(api_key, str):
        raise unprocessable("secret_invalid", "API key 不能为空", {"field": "api_key"})
    # 先校验密钥合法性（不落库）
    try:
        validate_secret_value(api_key)
    except SecretValidationError as e:
        raise unprocessable("secret_invalid", str(e), {"field": "api_key"})
    dup = conn.execute(
        "SELECT id FROM provider_configs WHERE template=? AND name=?", (template, name)
    ).fetchone()
    if dup is not None:
        raise conflict(
            "provider_name_taken",
            "该模板下已存在同名服务商「%s」；请在服务商卡片上配置或更换 API key，或填写其他名称" % name,
            {"name": name, "template": template, "provider_id": int(dup["id"])},
        )
    secret_name = "PROVIDER_%s_%s_API_KEY" % (str(template).upper(), secrets.token_hex(4).upper())
    st = _write_secret(conn, settings, secret_name, api_key, "file")
    ts = now_iso()
    try:
        with tx(conn):
            cur = conn.execute(
                """INSERT INTO provider_configs(template, name, base_url, secret_name, secret_source, fetch_mode, enabled,
                   created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    template,
                    name,
                    base_url,
                    secret_name,
                    "file",
                    tinfo["fetch_mode"],
                    1,
                    "主人",
                    ts,
                    ts,
                ),
            )
            pid = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        raise conflict(
            "provider_name_taken",
            "该模板下已存在同名服务商「%s」；请在服务商卡片上配置或更换 API key，或填写其他名称" % name,
            {"name": name, "template": template},
        )
    prow = _provider_row(conn, pid)
    run = True if body.get("run_test_pull") is None else bool(body.get("run_test_pull"))
    test = None
    pull = None
    if run:
        pull = _run_pull(conn, settings, prow)
        test = pull.get("test")
        prow = _provider_row(conn, pid)
    out: dict[str, Any] = {"provider": provider_dict(conn, settings, prow), "test": test, "pull": pull}
    if run:
        out["secret"] = {"configured": True, "masked_tail": st.masked_tail}
    return out


def _rewrite_model_urls(conn: sqlite3.Connection, pid: int, template: str, new_base: str, ts: str) -> None:
    """服务商 base_url 变化时同步重写已入库模型的 backend_config.url（同事务）。"""
    new_url = adapters.build_url(template, new_base)
    rows = conn.execute(
        "SELECT * FROM model_configs WHERE provider_config_id=?", (int(pid),)
    ).fetchall()
    for r in rows:
        cfg = _loads(r["backend_config_json"], {})
        if not isinstance(cfg, dict):
            cfg = {}
        cfg["url"] = new_url
        conn.execute(
            "UPDATE model_configs SET backend_config_json=?, updated_at=? WHERE key=?",
            (json.dumps(cfg, ensure_ascii=False), ts, r["key"]),
        )


# ================================================================ I4
def patch_provider(conn: sqlite3.Connection, settings: Settings, pid: int, fields: dict[str, Any]) -> dict[str, Any]:
    prow = _provider_row(conn, pid)
    d = dict(prow)
    new_name = d["name"]
    if "name" in fields:
        name = fields.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 50:
            raise unprocessable("name_invalid", "服务商名称需为 1–50 个字符", {})
        new_name = name.strip()
        if new_name != d["name"]:
            dup = conn.execute(
                "SELECT id FROM provider_configs WHERE template=? AND name=? AND id<>?",
                (d["template"], new_name, int(pid)),
            ).fetchone()
            if dup is not None:
                raise conflict("provider_name_taken", "该模板下已存在同名服务商「%s」" % new_name, {"name": new_name})
    new_base = d["base_url"]
    if "base_url" in fields and fields.get("base_url") is not None:
        raw = fields.get("base_url")
        if not isinstance(raw, str) or not raw.strip().startswith(("http://", "https://")):
            raise unprocessable("base_url_required", "请填写 http(s) base URL", {"field": "base_url"})
        new_base = raw.strip().rstrip("/")
    new_enabled = d["enabled"]
    if "enabled" in fields and fields.get("enabled") is not None:
        if not isinstance(fields.get("enabled"), bool):
            raise unprocessable("validation_error", "enabled 必须是布尔值", {})
        new_enabled = 1 if fields.get("enabled") else 0
    base_changed = new_base != d["base_url"]
    ts = now_iso()
    with tx(conn):
        conn.execute(
            "UPDATE provider_configs SET name=?, base_url=?, enabled=?, updated_at=? WHERE id=?",
            (new_name, new_base, int(new_enabled), ts, int(pid)),
        )
        if base_changed:
            _rewrite_model_urls(conn, int(pid), str(d["template"]), new_base, ts)
    row = _provider_row(conn, pid)
    return {"provider": provider_dict(conn, settings, row)}


# ================================================================ I5 / I6
def put_provider_key(
    conn: sqlite3.Connection,
    settings: Settings,
    pid: int,
    api_key: Any,
    run_test_pull: Any = None,
    *,
    base_url: Any = None,
) -> dict[str, Any]:
    prow = _provider_row(conn, pid)
    d = dict(prow)
    if not isinstance(api_key, str):
        raise unprocessable("secret_invalid", "API key 不能为空", {"field": "api_key"})
    # DEF-01（契约可选扩展）：key 重配时允许同时提交新的 base_url（仅非空时校验；非法 → 422 且不落任何写入）
    new_base = str(d["base_url"])
    if base_url is not None and not (isinstance(base_url, str) and not base_url.strip()):
        if not isinstance(base_url, str) or not base_url.strip().startswith(("http://", "https://")):
            raise unprocessable("base_url_required", "请填写 http(s) base URL", {"field": "base_url"})
        new_base = base_url.strip().rstrip("/")
    base_changed = new_base != str(d["base_url"])
    st = _write_secret(conn, settings, str(d["secret_name"]), api_key, str(d["secret_source"] or "file"))
    ts = now_iso()
    with tx(conn):
        if base_changed:
            conn.execute(
                "UPDATE provider_configs SET base_url=?, updated_at=? WHERE id=?",
                (new_base, ts, int(pid)),
            )
            _rewrite_model_urls(conn, int(pid), str(d["template"]), new_base, ts)
        else:
            conn.execute("UPDATE provider_configs SET updated_at=? WHERE id=?", (ts, int(pid)))
    run = True if run_test_pull is None else bool(run_test_pull)
    test = None
    pull = None
    if run:
        prow = _provider_row(conn, pid)
        pull = _run_pull(conn, settings, prow)
        test = pull.get("test")
    return {
        "secret": {"configured": True, "masked_tail": st.masked_tail},
        "test": test,
        "pull": pull,
    }


def delete_provider_key(conn: sqlite3.Connection, settings: Settings, pid: int) -> dict[str, Any]:
    prow = _provider_row(conn, pid)
    name = str(prow["secret_name"])
    source = str(prow["secret_source"] or "file")
    try:
        secret_delete(settings.secrets, name, source)
        st = secret_status(settings.secrets, name, source)
        configured = bool(st.configured)
        tail = st.masked_tail if configured else None
    except SecretStoreUnavailableError as e:
        raise conflict("secret_keychain_unavailable", str(e), {"provider_id": int(pid)})
    except SecretStoreError as e:
        raise conflict("secret_store_untrusted", str(e), {"provider_id": int(pid)})
    with tx(conn):
        conn.execute("UPDATE provider_configs SET updated_at=? WHERE id=?", (now_iso(), int(pid)))
    return {"secret": {"configured": configured, "masked_tail": tail}}


# ================================================================ I7 / I8 / I9
def test_provider(conn: sqlite3.Connection, settings: Settings, pid: int) -> dict[str, Any]:
    prow = _provider_row(conn, pid)
    return _run_test(conn, settings, prow)


def pull_provider(conn: sqlite3.Connection, settings: Settings, pid: int) -> dict[str, Any]:
    prow = _provider_row(conn, pid)
    return _run_pull(conn, settings, prow)


def list_candidates(conn: sqlite3.Connection, settings: Settings, pid: int, *, only: str = "image") -> dict[str, Any]:
    prow = _provider_row(conn, pid)
    template = str(prow["template"])
    if only not in ("image", "all"):
        raise unprocessable("validation_error", "only 只能是 image 或 all", {"allowed": ["image", "all"]})
    stored = _loads(prow["last_pull_json"], None)
    candidates: list[dict[str, Any]] = []
    source = "builtin" if adapters.TEMPLATE_BY_ID.get(template, {}).get("fetch_mode") == "builtin_catalog" else "auto"
    if isinstance(stored, dict):
        source = stored.get("source") or source
        imported = _imported_map(conn, int(pid))
        for c in stored.get("candidates") or []:
            if not isinstance(c, dict):
                continue
            cand = dict(c)
            rid = str(cand.get("remote_id") or "")
            cand["already_imported"] = rid in imported
            cand["model_key_if_imported"] = imported.get(rid)
            if only == "image" and cand.get("kind") != "image":
                continue
            candidates.append(cand)
    return {"candidates": candidates, "pulled_at": prow["last_pull_at"], "source": source}


# ================================================================ I10
def _unique_model_key(conn: sqlite3.Connection, base: str) -> str:
    key = base
    idx = 2
    while conn.execute("SELECT 1 FROM model_configs WHERE key=?", (key,)).fetchone():
        suffix = "-%d" % idx
        key = base[: 60 - len(suffix)] + suffix
        idx += 1
    return key


def import_models(conn: sqlite3.Connection, settings: Settings, pid: int, body: dict[str, Any]) -> dict[str, Any]:
    prow = _provider_row(conn, pid)
    last_test = _loads(prow["last_test_json"], None)
    status = last_test.get("status") if isinstance(last_test, dict) else None
    if status not in ("ok", "unverified"):
        raise conflict(
            "provider_not_verified",
            "请先通过服务商测试（POST /api/wb/providers/%d/test）后再入库模型" % int(pid),
            {"provider_id": int(pid), "last_test_status": status},
        )
    selections = body.get("selections")
    if not isinstance(selections, list) or not selections:
        raise unprocessable("validation_error", "请至少勾选 1 个候选模型", {})
    enable = True if body.get("enable") is None else bool(body.get("enable"))
    template = str(prow["template"])
    timeout_s = _timeout(settings)
    stored_pull = _loads(prow["last_pull_json"], None)
    cand_map: dict[str, dict[str, Any]] = {}
    if isinstance(stored_pull, dict):
        for c in stored_pull.get("candidates") or []:
            if isinstance(c, dict) and c.get("remote_id"):
                cand_map[str(c["remote_id"])] = c
    if not cand_map and template in ("volcengine", "minimax"):
        for c in adapters.builtin_candidates(template, _imported_map(conn, int(pid))):
            cand_map[str(c["remote_id"])] = c
    created: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    ts = now_iso()
    for sel in selections:
        if not isinstance(sel, dict):
            skipped.append({"remote_id": None, "reason": "invalid_selection"})
            continue
        remote_id = sel.get("remote_id")
        if not isinstance(remote_id, str) or not remote_id.strip():
            skipped.append({"remote_id": remote_id, "reason": "invalid_remote_id"})
            continue
        remote_id = remote_id.strip()
        cand = cand_map.get(remote_id)
        if cand is None:
            skipped.append({"remote_id": remote_id, "reason": "candidate_not_found"})
            continue
        display_name = sel.get("display_name")
        if display_name is None or (isinstance(display_name, str) and not display_name.strip()):
            display_name = cand.get("display_name_suggested") or remote_id
        caps = dict(cand.get("capabilities_suggested") or {})
        sel_caps = sel.get("capabilities")
        if isinstance(sel_caps, dict):
            caps.update(sel_caps)
        unit_price = cand.get("unit_price_cents_suggested")
        if isinstance(unit_price, bool) or not isinstance(unit_price, int) or unit_price < 0:
            unit_price = None
        price_source = cand.get("price_source_suggested") if unit_price is not None else None
        if unit_price is not None and price_source not in ("provider_metadata", "builtin_table"):
            price_source = "provider_metadata"
        params_schema = adapters.params_schema_for(remote_id, caps)
        default_params = adapters.default_params_for(remote_id, caps)
        backend_config = adapters.backend_config_for(
            template,
            str(prow["base_url"]),
            remote_id,
            caps,
            str(prow["secret_name"]),
            unit_price,
            timeout_s=timeout_s,
        )
        model_source = "builtin" if str(prow["fetch_mode"]) == "builtin_catalog" else "pulled"
        existing = conn.execute(
            "SELECT * FROM model_configs WHERE provider_config_id=? AND remote_model_id=?",
            (int(pid), remote_id),
        ).fetchone()
        if existing is not None:
            model_key = str(existing["key"])
            is_update = True
        else:
            base = adapters.slug_key(int(pid), remote_id)
            model_key = _unique_model_key(conn, base)
            is_update = False
        payload = {
            "key": model_key,
            "display_name": display_name,
            "backend_kind": "http_json",
            "enabled": enable,
            "is_default": False,
            "provider": prow["name"],
            "model_name": remote_id,
            "capabilities": caps,
            "params_schema": params_schema,
            "default_params": default_params,
            "backend_config": backend_config,
            "secret_name": prow["secret_name"],
            "secret_source": prow["secret_source"] or "file",
        }
        try:
            v = models_svc.validate_model_payload(payload, key=model_key)
        except ApiError as e:
            skipped.append({"remote_id": remote_id, "reason": e.code, "message": e.message})
            continue
        price_updated_at = ts if unit_price is not None else None
        try:
            if is_update:
                with tx(conn):
                    conn.execute(
                        """UPDATE model_configs SET display_name=?, backend_kind=?, enabled=?, provider=?, model_name=?,
                           capabilities_json=?, params_schema_json=?, default_params_json=?, backend_config_json=?,
                           secret_name=?, secret_source=?, updated_at=?, provider_config_id=?, remote_model_id=?,
                           model_source=?, unit_price_cents=?, price_source=?, price_updated_at=?
                           WHERE key=?""",
                        (
                            v["display_name"],
                            v["backend_kind"],
                            1 if v["enabled"] else 0,
                            v["provider"],
                            v["model_name"],
                            json.dumps(v["capabilities"], ensure_ascii=False),
                            json.dumps(v["params_schema"], ensure_ascii=False),
                            json.dumps(v["default_params"], ensure_ascii=False),
                            json.dumps(v["backend_config"], ensure_ascii=False),
                            v["secret_name"],
                            v["secret_source"],
                            ts,
                            int(pid),
                            remote_id,
                            model_source,
                            unit_price,
                            price_source,
                            price_updated_at,
                            model_key,
                        ),
                    )
                    audit_event(conn, "model", model_key, "model.update", {"model_key": model_key, "provider_config_id": int(pid)})
                updated.append(model_summary(conn, settings, conn.execute("SELECT * FROM model_configs WHERE key=?", (model_key,)).fetchone()))
            else:
                with tx(conn):
                    conn.execute(
                        """INSERT INTO model_configs
                           (key, display_name, backend_kind, enabled, is_default, provider, model_name,
                            capabilities_json, params_schema_json, default_params_json, backend_config_json,
                            secret_name, secret_source, last_test_at, last_test_json, created_at, updated_at,
                            provider_config_id, remote_model_id, model_source, unit_price_cents, price_source, price_updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            model_key,
                            v["display_name"],
                            v["backend_kind"],
                            1 if v["enabled"] else 0,
                            0,
                            v["provider"],
                            v["model_name"],
                            json.dumps(v["capabilities"], ensure_ascii=False),
                            json.dumps(v["params_schema"], ensure_ascii=False),
                            json.dumps(v["default_params"], ensure_ascii=False),
                            json.dumps(v["backend_config"], ensure_ascii=False),
                            v["secret_name"],
                            v["secret_source"],
                            prow["last_test_at"],
                            prow["last_test_json"],
                            ts,
                            ts,
                            int(pid),
                            remote_id,
                            model_source,
                            unit_price,
                            price_source,
                            price_updated_at,
                        ),
                    )
                    audit_event(
                        conn,
                        "model",
                        model_key,
                        "model.create",
                        {"model_key": model_key, "backend_kind": "http_json", "secret_names": [str(prow["secret_name"])]},
                    )
                created.append(model_summary(conn, settings, conn.execute("SELECT * FROM model_configs WHERE key=?", (model_key,)).fetchone()))
        except sqlite3.IntegrityError:
            skipped.append({"remote_id": remote_id, "reason": "model_key_exists"})
    return {"created": created, "updated": updated, "skipped": skipped}


# ================================================================ I11 / I12
def set_model_enabled(conn: sqlite3.Connection, settings: Settings, key: str, enabled: bool) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM model_configs WHERE key=?", (key,)).fetchone()
    if row is None:
        raise not_found("模型配置不存在", "model_not_found", {"model_key": key})
    if (row["model_source"] or "manual") == "placeholder":
        raise conflict("model_placeholder", "占位模型不可启停", {"model_key": key})
    with tx(conn):
        conn.execute(
            "UPDATE model_configs SET enabled=?, updated_at=? WHERE key=?", (1 if enabled else 0, now_iso(), key)
        )
    row = conn.execute("SELECT * FROM model_configs WHERE key=?", (key,)).fetchone()
    return {"model": model_summary(conn, settings, row)}


def test_model(conn: sqlite3.Connection, settings: Settings, key: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM model_configs WHERE key=?", (key,)).fetchone()
    if row is None:
        raise not_found("模型配置不存在", "model_not_found", {"model_key": key})
    if row["provider_config_id"] is None:
        raise conflict("model_not_provider", "该模型不是服务商入库模型，请使用旧接口 /api/models/{key}/test", {"model_key": key})
    prow = _provider_row(conn, int(row["provider_config_id"]))
    test = _run_test(conn, settings, prow)
    with tx(conn):
        conn.execute(
            "UPDATE model_configs SET last_test_at=?, last_test_json=?, updated_at=? WHERE key=?",
            (test["tested_at"], json.dumps(_stored_test(test), ensure_ascii=False), now_iso(), key),
        )
    return test
