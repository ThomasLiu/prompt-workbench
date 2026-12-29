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
    paid = get_paid(request)
    return paid.snapshot(force=bool(force))


@router.post("/system/kill")
async def system_kill(request: Request) -> dict[str, Any]:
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
    return {"result": result, "status": snap}


@router.get("/system/info")
def system_info(request: Request) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    conn = connect(settings)
    try:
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
    finally:
        conn.close()
    gc = maintenance.gc_preview(settings)
    dirs = maintenance.dir_stats(settings)
    return {
        "wb_home": str(settings.home),
        "db_path": str(settings.db_path),
        "definitions": {
            "llm": settings.safe_public_config()["llm"],
            "vlm": settings.safe_public_config()["vlm"],
            "aux_daily_cap_cny": settings.safe_public_config()["aux_daily_cap_cny"],
            "max_n_per_generation": settings.safe_public_config()["max_n_per_generation"],
            "paid_status_ttl_s": settings.safe_public_config()["paid_status_ttl_s"],
            "imagegen_path": settings.safe_public_config()["imagegen_path"],
            "version": settings.safe_public_config()["version"],
        },
        "dirs": dirs,
        "gc_preview": {k: v for k, v in gc.items() if k != "orphans"},
        "consent": {"img2prompt_at": consent},
        "counts": counts,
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
