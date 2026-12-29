"""系统路由：health / paid-status 代理 / kill / 系统信息 / 同意声明。

（M0 骨架；后续里程碑在此追加或挂载其他路由模块。）
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ..config import Settings
from ..db import connect
from ..paid import PaidError
from ..services import maintenance
from ..services.audit import set_setting
from ..util import now_iso
from .errors import ApiError, payload

router = APIRouter(prefix="/api")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_paid(request: Request):
    return request.app.state.paid


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    db_ok = False
    try:
        conn = connect(settings)
        try:
            conn.execute("SELECT 1").fetchone()
            db_ok = True
        finally:
            conn.close()
    except Exception:
        db_ok = False
    return {
        "ok": True,
        "version": settings.safe_public_config().get("version"),
        "wb_home": str(settings.home),
        "db_ok": db_ok,
    }


@router.get("/system/paid-status")
def paid_status(request: Request, force: bool = False) -> dict[str, Any]:
    """可选付费后端（paid_imagegen/paid_guard）诊断信息；不参与工作台限额、底部栏与提交预检。"""
    paid = get_paid(request)
    snap = paid.snapshot(force=bool(force))
    return {
        **snap,
        "diagnostic_only": True,
        "optional_backend": True,
        "note": "可选付费后端诊断；不参与工作台限额、底部额度栏与生成提交预检",
    }


@router.post("/system/kill")
async def system_kill(request: Request) -> dict[str, Any]:
    """可选付费后端的紧急停用（仅影响 imagegen 脚本自身；不参与工作台限额与提交判断）。"""
    settings: Settings = request.app.state.settings
    paid = request.app.state.paid
    try:
        body = await request.json()
    except Exception:
        body = {}
    reason = str((body or {}).get("reason") or "workbench kill")[:200]
    result = paid.kill(reason)
    settings.log("POST /api/system/kill -> kill ok=%s exit=%s" % (result.get("ok"), result.get("exit_code")))
    snap = paid.snapshot(force=True)
    return {
        "result": result,
        "status": snap,
        "diagnostic_only": True,
        "optional_backend": True,
        "note": "可选付费后端控制；不参与工作台限额与提交预检",
    }


@router.get("/system/info")
def system_info(request: Request) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    conn = connect(settings)
    try:
        from ..services import models as models_svc
        from ..services import quota as quota_svc

        consent_row = conn.execute(
            "SELECT value_json, updated_at FROM app_settings WHERE key='consent_img2prompt_at'"
        ).fetchone()
        consent = None
        if consent_row:
            try:
                import json as _json

                consent = _json.loads(consent_row["value_json"])
            except Exception:
                consent = consent_row["value_json"]
        from ..services.images import pending_counts

        counts = pending_counts(conn)
        models = models_svc.list_models(conn, secrets=settings.secrets)
        capabilities = models_svc.list_capabilities(conn, secrets=settings.secrets)
        quota = quota_svc.quota_status(conn)
    finally:
        conn.close()
    gc = maintenance.gc_preview(settings)
    dirs = maintenance.dir_stats(settings)
    public = settings.safe_public_config()
    optional_paid = [
        {"key": m["key"], "display_name": m["display_name"], "enabled": m["enabled"]}
        for m in models
        if m.get("backend_kind") == "paid_imagegen"
    ]
    return {
        "wb_home": str(settings.home),
        "db_path": str(settings.db_path),
        "definitions": {
            "version": public["version"],
            "max_n_per_generation": public["max_n_per_generation"],
            "context_turns": public["context_turns"],
            "optional_paid_imagegen_path": public["optional_paid_imagegen_path"],
            "quota": {
                "enabled": quota["enabled"],
                "daily_cny": quota["daily_cny"],
                "total_cny": quota["total_cny"],
            },
            "optional_paid_backend": {
                "used": any(m["enabled"] for m in optional_paid),
                "models": optional_paid,
            },
        },
        "dirs": dirs,
        "gc_preview": {k: v for k, v in gc.items() if k != "orphans"},
        "consent": {"img2prompt_at": consent},
        "counts": counts,
        "models": [
            {
                "key": m["key"],
                "display_name": m["display_name"],
                "backend_kind": m["backend_kind"],
                "enabled": m["enabled"],
                "is_default": m["is_default"],
                "capability_tags": m.get("capability_tags") or [],
                "secret_name": m.get("secret_name"),
                "secret_source": m.get("secret_source"),
                "secret_configured": m.get("secret_configured"),
                "masked_tail": m.get("masked_tail"),
                "last_test": m.get("last_test"),
            }
            for m in models
        ],
        "capabilities": [
            {
                "capability": c["capability"],
                "label": c["label"],
                "status": c["status"],
                "effective_model_key": c["effective_model_key"],
                "warning": c["warning"],
                "secret_warning": c["secret_warning"],
            }
            for c in capabilities
        ],
        "quota": {
            "enabled": quota["enabled"],
            "daily_cny": quota["daily_cny"],
            "total_cny": quota["total_cny"],
            "today_used_cny": quota["today_used_cny"],
            "total_used_cny": quota["total_used_cny"],
        },
    }


@router.post("/system/consent")
async def set_consent(request: Request) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    try:
        body = await request.json()
    except Exception:
        body = {}
    kind = str((body or {}).get("kind") or "")
    accepted = bool((body or {}).get("accepted", True))
    if kind != "img2prompt":
        raise ApiError(422, "validation_error", "不支持的同意类型", {"allowed": ["img2prompt"]})
    conn = connect(settings)
    try:
        key = "consent_img2prompt_at"
        if accepted:
            from ..db import tx

            with tx(conn):
                set_setting(conn, key, now_iso())
        else:
            from ..db import tx

            with tx(conn):
                conn.execute("DELETE FROM app_settings WHERE key=?", (key,))
    finally:
        conn.close()
    return {"ok": True, "kind": kind, "accepted": accepted, "recorded_at": now_iso() if accepted else None}
