"""工作台接口：文件夹会话、草稿与敲定版本（C1–C10）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from ..services import wb_chat as svc
from .actor import Actor
from .deps import (
    get_actor,
    get_conn,
    get_origin,
    get_settings,
    require_chat_post_dep,
    require_owner_dep,
)

router = APIRouter(prefix="/api/wb")


class DraftInput(BaseModel):
    positive: str | None = None
    negative: str | None = None
    note: str | None = None
    cited_annotation_ids: list[int] | None = None


class AnnotationReplyInput(BaseModel):
    annotation_id: int
    reply: str | None = None


class MessageBody(BaseModel):
    body: str | None = None
    client_token: str | None = None
    reply_to_id: int | None = None
    draft: DraftInput | None = None
    annotation_replies: list[AnnotationReplyInput] | None = None


class RetryBody(BaseModel):
    client_token: str | None = None


class DraftPatchBody(BaseModel):
    positive: str | None = None
    negative: str | None = None
    note: str | None = None


class DiscardBody(BaseModel):
    client_token: str | None = None


class FinalizeBody(BaseModel):
    draft_id: int | None = None


@router.get("/folders/{fid}/messages")
def list_messages(
    fid: int,
    after_id: int | None = None,
    before_id: int | None = None,
    limit: int = 100,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_messages(conn, settings, fid, after_id=after_id, before_id=before_id, limit=limit)


@router.post("/folders/{fid}/messages", status_code=201)
def post_message(
    fid: int,
    body: MessageBody,
    actor: Actor = Depends(require_chat_post_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
    origin: str = Depends(get_origin),
):
    status, payload = svc.post_message(conn, settings, fid, actor, body.model_dump(), origin=origin)
    from fastapi.responses import JSONResponse

    return JSONResponse(content=payload, status_code=status)


@router.post("/folders/{fid}/messages/{mid}/retry")
def retry_message(
    fid: int,
    mid: int,
    body: RetryBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
    origin: str = Depends(get_origin),
):
    return svc.retry_message(conn, settings, fid, mid, actor, origin=origin)


@router.get("/folders/{fid}/drafts")
def list_drafts(
    fid: int,
    status: str | None = None,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_drafts(conn, settings, fid, status=status)


@router.patch("/drafts/{did}")
def patch_draft(
    did: int,
    body: DraftPatchBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.patch_draft(conn, settings, did, actor, body.model_dump(exclude_unset=True))


@router.post("/drafts/{did}/discard")
def discard_draft(
    did: int,
    body: DiscardBody | None = Body(default=None),
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.discard_draft(conn, settings, did, actor)


@router.post("/folders/{fid}/finalize", status_code=201)
def finalize_folder(
    fid: int,
    body: FinalizeBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.finalize_draft(conn, settings, fid, actor, body.draft_id)


@router.get("/folders/{fid}/versions")
def list_versions(
    fid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_versions(conn, settings, fid)


@router.get("/folders/{fid}/versions/current")
def current_version(
    fid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.current_version(conn, settings, fid)


@router.get("/versions/{vid}")
def get_version(
    vid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_version(conn, settings, vid)
