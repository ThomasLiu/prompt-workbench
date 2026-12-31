"""工作台接口：图片、批注、评审请求（E1–E11）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from ..services import wb_annotations as anno_svc
from ..services import wb_images as images_svc
from ..services import wb_review as review_svc
from .actor import Actor
from .deps import get_actor, get_conn, get_origin, get_settings, require_owner_dep

router = APIRouter(prefix="/api/wb")


class AnnotationBody(BaseModel):
    shape: str | None = None
    geometry: dict[str, Any] | None = None
    text: str | None = None


class AnnotationPatchBody(BaseModel):
    text: str | None = None
    geometry: dict[str, Any] | None = None


class ReviewImageInput(BaseModel):
    image_id: int | None = None
    annotation_ids: list[int] | None = None
    overlay_preview_png_base64: str | None = None
    overlay_width: int | None = None
    overlay_height: int | None = None


class ReviewRequestBody(BaseModel):
    folder_id: int | None = None
    images: list[ReviewImageInput] | None = None


@router.get("/images")
def list_images(
    q: str | None = None,
    project: int | None = None,
    folder: int | None = None,
    model: str | None = None,
    tag: str | None = None,
    by: str | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    status: str | None = None,
    sort: str | None = None,
    group: int | None = None,
    limit: int = 50,
    offset: int = 0,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return images_svc.list_images(
        conn,
        settings,
        {
            "q": q,
            "project": project,
            "folder": folder,
            "model": model,
            "tag": tag,
            "by": by,
            "from": from_,
            "to": to,
            "status": status,
            "sort": sort,
            "group": group,
            "limit": limit,
            "offset": offset,
        },
        actor,
    )


@router.get("/images/{iid}")
def get_image(
    iid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return images_svc.get_image_detail(conn, settings, iid, actor)


@router.get("/images/{iid}/file")
def get_image_file(
    iid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return images_svc.image_file_response(conn, settings, iid)


@router.get("/images/{iid}/annotations")
def list_annotations(
    iid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return anno_svc.list_for_image(conn, settings, iid)


@router.post("/images/{iid}/annotations", status_code=201)
def create_annotation(
    iid: int,
    body: AnnotationBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return anno_svc.create_annotation(conn, settings, iid, actor, body.model_dump())


@router.patch("/annotations/{aid}")
def patch_annotation(
    aid: int,
    body: AnnotationPatchBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return anno_svc.patch_annotation(conn, settings, aid, actor, body.model_dump(exclude_unset=True))


@router.delete("/annotations/{aid}")
def delete_annotation(
    aid: int,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return anno_svc.delete_annotation(conn, settings, aid, actor)


@router.post("/review-requests", status_code=201)
def create_review_request(
    body: ReviewRequestBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
    origin: str = Depends(get_origin),
):
    return review_svc.create_review_request(conn, settings, actor, body.model_dump(), origin=origin)


@router.get("/review-requests/{rrid}")
def get_review_request(
    rrid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return review_svc.get_review_request(conn, settings, rrid)


@router.get("/review-requests/{rrid}/items/{seq}/overlay")
def get_review_item_overlay(
    rrid: int,
    seq: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return review_svc.overlay_response_by_item(conn, settings, rrid, seq)


@router.get("/images/{iid}/overlay")
def get_image_overlay(
    iid: int,
    review_request_id: int | None = None,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return review_svc.overlay_response_for_image(conn, settings, iid, review_request_id=review_request_id)
