"""工作台接口：生成面板、预估、生成组、批次与图片批量读（D1–D11）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from ..services import wb_generations as svc
from .actor import Actor, get_actor
from .deps import get_conn, get_queue, get_settings

router = APIRouter(prefix="/api/wb")


class EstimateItem(BaseModel):
    model_key: str | None = None
    n: int | None = None
    params: dict[str, Any] | None = None


class EstimateBody(BaseModel):
    items: list[EstimateItem] | None = None
    prompt_source: str | None = None
    version_id: int | None = None
    draft_id: int | None = None
    origin_type: str | None = None
    source_image_id: int | None = None
    reuse_recorded_params: bool | None = None
    use_ref_image: bool | None = None
    params: dict[str, Any] | None = None


class SubmitItem(BaseModel):
    model_key: str | None = None
    n: int | None = None
    params: dict[str, Any] | None = None


class SubmitBody(BaseModel):
    items: list[SubmitItem] | None = None
    prompt_source: str | None = None
    version_id: int | None = None
    draft_id: int | None = None
    origin_type: str | None = None
    source_image_id: int | None = None
    reuse_recorded_params: bool | None = None
    use_ref_image: bool | None = None
    client_token: str | None = None


@router.get("/models")
def list_models_panel(
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_panel_models(conn, settings)


@router.get("/folders/{fid}/generation-panel")
def generation_panel(
    fid: int,
    based_on_image_id: int | None = None,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_generation_panel(conn, settings, fid, based_on_image_id=based_on_image_id)


@router.get("/folders/{fid}/generation-defaults")
def generation_defaults(
    fid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_generation_defaults(conn, settings, fid)


@router.post("/folders/{fid}/generations/estimate")
def estimate_generation(
    fid: int,
    body: EstimateBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.estimate_group(conn, settings, fid, body.model_dump())


@router.post("/folders/{fid}/generations")
def submit_group(
    fid: int,
    body: SubmitBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
    queue=Depends(get_queue),
):
    status, payload = svc.submit_group(conn, settings, fid, actor, body.model_dump(), queue=queue)
    from fastapi.responses import JSONResponse

    return JSONResponse(content=payload, status_code=status)


@router.get("/folders/{fid}/generation-groups")
def list_groups(
    fid: int,
    limit: int = 50,
    offset: int = 0,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_groups(conn, settings, fid, limit=limit, offset=offset)


@router.get("/generation-groups/{gid}")
def get_group(
    gid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_group_detail(conn, settings, gid)


@router.get("/generation-groups/{gid}/progress")
def group_progress(
    gid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.group_progress(conn, settings, gid)


@router.get("/generations/{gid}")
def get_generation(
    gid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_batch_detail(conn, settings, gid)


@router.get("/generations")
def list_generations(
    folder_id: int | None = None,
    group_id: int | None = None,
    model_key: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_batches(
        conn,
        settings,
        folder_id=folder_id,
        group_id=group_id,
        model_key=model_key,
        status=status,
        limit=limit,
        offset=offset,
    )


@router.get("/images/batch")
def images_batch(
    ids: str | None = None,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.images_batch(conn, settings, ids, actor)
