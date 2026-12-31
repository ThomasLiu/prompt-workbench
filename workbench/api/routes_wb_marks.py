"""工作台接口：标记、审阅、定稿、下载与导出（F1–F13）。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel

from ..services import wb_export as export_svc
from ..services import wb_marks as svc
from .actor import Actor
from .deps import (
    get_actor,
    get_conn,
    get_settings,
    require_bot_dep,
    require_finalize_dep,
    require_owner_dep,
)

router = APIRouter(prefix="/api/wb")


class GoodBody(BaseModel):
    good: bool | None = None
    note: str | None = None


class NoteBody(BaseModel):
    note: str | None = None


class BatchIdsBody(BaseModel):
    image_ids: list[int] | None = None


@router.put("/images/{iid}/good")
def set_good(
    iid: int,
    body: GoodBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.set_good(conn, settings, iid, actor, body.good, body.note)


@router.post("/images/{iid}/review/request")
def review_request_mark(
    iid: int,
    body: NoteBody | None = Body(default=None),
    actor: Actor = Depends(require_bot_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.review_request_mark(conn, settings, iid, actor, body.note if body else None)


@router.post("/images/{iid}/review/withdraw")
def review_withdraw(
    iid: int,
    actor: Actor = Depends(require_bot_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.review_withdraw(conn, settings, iid, actor)


@router.post("/images/{iid}/review/seen")
def review_seen(
    iid: int,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.review_seen(conn, settings, iid, actor)


@router.post("/images/{iid}/review/return")
def review_return(
    iid: int,
    body: NoteBody | None = Body(default=None),
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.review_return(conn, settings, iid, actor, body.note if body else None)


@router.get("/review/pending")
def pending_review(
    project_id: int | None = None,
    folder_id: int | None = None,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.pending_review(conn, settings, actor, project_id=project_id, folder_id=folder_id)


@router.post("/images/{iid}/finalize")
def finalize_image(
    iid: int,
    actor: Actor = Depends(require_finalize_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.finalize_image(conn, settings, iid, actor)


@router.delete("/images/{iid}/finalize")
def unfinalize_image(
    iid: int,
    actor: Actor = Depends(require_finalize_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.unfinalize_image(conn, settings, iid, actor)


@router.post("/images/finalize-batch")
def finalize_batch(
    body: BatchIdsBody,
    actor: Actor = Depends(require_finalize_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.finalize_batch(conn, settings, actor, body.image_ids)


@router.post("/images/unfinalize-batch")
def unfinalize_batch(
    body: BatchIdsBody,
    actor: Actor = Depends(require_finalize_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.unfinalize_batch(conn, settings, actor, body.image_ids)


@router.get("/folders/{fid}/finalized")
def list_finalized(
    fid: int,
    limit: int = 50,
    offset: int = 0,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_finalized(conn, settings, fid, actor, limit=limit, offset=offset)


@router.get("/images/{iid}/download")
def download_image(
    iid: int,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return export_svc.download_image(conn, settings, iid, actor)


@router.get("/folders/{fid}/finalized/export")
def export_finalized(
    fid: int,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return export_svc.export_finalized_zip(conn, settings, fid, actor)
