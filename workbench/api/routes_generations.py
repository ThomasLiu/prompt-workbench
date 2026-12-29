"""生成批次、产物读回、花费统计路由。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..services import generations as gen_svc
from ..util import date_days_ago, redact, safe_join_inside
from .deps import get_conn, get_paid, get_queue, get_settings
from .errors import ApiError, not_found

router = APIRouter(prefix="/api")


class EstimateBody(BaseModel):
    prompt_id: int | None = None
    version_id: int | None = None
    positive: str | None = None
    negative: str | None = None
    model_key: str
    params: dict[str, Any] = Field(default_factory=dict)
    n: int | None = None
    mode: str | None = None
    ref_upload_ids: list[int] = Field(default_factory=list)
    raw_passthrough: dict[str, Any] | None = None


class GenerationCreate(BaseModel):
    prompt_id: int
    version_id: int | None = None
    model_key: str
    n: int | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    mode: str | None = None
    ref_upload_ids: list[int] = Field(default_factory=list)
    client_token: str
    approval_id: str | None = None
    raw_passthrough: dict[str, Any] | None = None


class RetryBody(BaseModel):
    failed_only: bool = True
    params_override: dict[str, Any] | None = None
    client_token: str
    approval_id: str | None = None


@router.post("/generations/estimate")
def estimate(body: EstimateBody, conn=Depends(get_conn), paid=Depends(get_paid), settings=Depends(get_settings)):
    return gen_svc.estimate_generation(conn, settings, paid, body.model_dump())


@router.post("/generations", status_code=202)
def submit(
    body: GenerationCreate,
    conn=Depends(get_conn),
    paid=Depends(get_paid),
    settings=Depends(get_settings),
    queue=Depends(get_queue),
):
    return gen_svc.submit_generation(conn, settings, paid, queue, body.model_dump())


@router.get("/generations")
def list_generations(
    prompt_id: int | None = None,
    version_id: int | None = None,
    model_key: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    conn=Depends(get_conn),
):
    return gen_svc.list_generations(
        conn,
        prompt_id=prompt_id,
        version_id=version_id,
        model_key=model_key,
        status=status,
        limit=limit,
        offset=offset,
    )


@router.get("/generations/{gid}")
def get_generation(gid: int, conn=Depends(get_conn)):
    return gen_svc.get_generation(conn, gid)


@router.post("/generations/{gid}/cancel")
def cancel_generation(gid: int, conn=Depends(get_conn)):
    return gen_svc.cancel_generation(conn, gid)


@router.post("/generations/{gid}/retry", status_code=202)
def retry_generation(
    gid: int,
    body: RetryBody,
    conn=Depends(get_conn),
    paid=Depends(get_paid),
    settings=Depends(get_settings),
    queue=Depends(get_queue),
):
    return gen_svc.retry_generation(conn, settings, paid, queue, gid, body.model_dump())


@router.get("/generation-items/{iid}/image")
def get_item_image(iid: int, conn=Depends(get_conn), settings=Depends(get_settings)):
    row = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(iid),)).fetchone()
    if not row or not row["output_rel_path"]:
        raise not_found("产物不存在", "output_not_found")
    try:
        path = safe_join_inside(settings.home, str(row["output_rel_path"]))
    except ValueError:
        raise ApiError(400, "invalid_path", "产物路径越界")
    if not path.is_file():
        raise not_found("产物文件已丢失", "output_file_missing")
    return FileResponse(
        str(path),
        media_type=str(row["mime"] or "application/octet-stream"),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get("/reports/spend")
def reports_spend(
    days: int = 30,
    conn=Depends(get_conn),
    paid=Depends(get_paid),
    settings=Depends(get_settings),
):
    days = max(1, min(int(days or 30), 365))
    since = date_days_ago(days)
    budget = None
    report = None
    errors: list[str] = []
    try:
        snap = paid.snapshot()
        budget = snap.get("budget") if snap.get("budget") is not None else snap.get("budget_summary")
        if snap.get("error"):
            errors.append(redact(snap["error"], settings.secrets.all_values()))
    except Exception as e:  # noqa: BLE001
        errors.append(redact(str(e), settings.secrets.all_values()))
    try:
        report = paid.report(since=since)
    except Exception as e:  # noqa: BLE001
        errors.append(redact(str(e), settings.secrets.all_values()))

    by_model_rows = conn.execute(
        """SELECT g.model_key AS model_key,
                  COUNT(DISTINCT g.id) AS generations,
                  COALESCE(SUM(CASE WHEN i.status='succeeded' THEN 1 ELSE 0 END), 0) AS succeeded_items,
                  COALESCE(SUM(CASE WHEN i.status='failed' THEN 1 ELSE 0 END), 0) AS failed_items,
                  COALESCE(SUM(CASE WHEN i.cached=1 THEN 1 ELSE 0 END), 0) AS cached_items,
                  COALESCE(SUM(i.cost_cny), 0) AS cost_cny
           FROM generations g LEFT JOIN generation_items i ON i.generation_id = g.id
           WHERE g.created_at >= ?
           GROUP BY g.model_key ORDER BY cost_cny DESC""",
        (since,),
    ).fetchall()
    by_prompt_rows = conn.execute(
        """SELECT g.prompt_id AS prompt_id, p.title AS title,
                  COUNT(DISTINCT g.id) AS generations,
                  COALESCE(SUM(i.cost_cny), 0) AS cost_cny
           FROM generations g
           JOIN prompts p ON p.id = g.prompt_id
           LEFT JOIN generation_items i ON i.generation_id = g.id
           WHERE g.created_at >= ?
           GROUP BY g.prompt_id, p.title ORDER BY cost_cny DESC LIMIT 20""",
        (since,),
    ).fetchall()
    totals_row = conn.execute(
        """SELECT COUNT(DISTINCT g.id) AS generations, COUNT(i.id) AS items,
                  COALESCE(SUM(i.cost_cny), 0) AS cost_cny,
                  COALESCE(SUM(CASE WHEN i.status='succeeded' THEN 1 ELSE 0 END), 0) AS succeeded_items,
                  COALESCE(SUM(CASE WHEN i.cached=1 THEN 1 ELSE 0 END), 0) AS cached_items
           FROM generations g LEFT JOIN generation_items i ON i.generation_id = g.id
           WHERE g.created_at >= ?""",
        (since,),
    ).fetchone()

    def _row(r):
        d = dict(r)
        if "cost_cny" in d:
            d["cost_cny"] = float(d["cost_cny"] or 0)
        return d

    return {
        "days": days,
        "since": since,
        "budget": budget,
        "report": report,
        "workbench_by_model": [_row(r) for r in by_model_rows],
        "workbench_by_prompt": [_row(r) for r in by_prompt_rows],
        "workbench_totals": _row(totals_row),
        "errors": errors,
    }
