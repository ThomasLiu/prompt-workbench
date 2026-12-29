"""提示词与版本路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from ..services import prompts as prompts_svc
from ..services import versions as versions_svc
from .deps import get_conn

router = APIRouter(prefix="/api")


class PromptCreate(BaseModel):
    title: str
    tags: list[str] = Field(default_factory=list)
    description: str = ""
    positive: str = ""
    negative: str = ""
    note: str = ""


class PromptPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    archived: bool | None = None


class VersionCreate(BaseModel):
    positive: str
    negative: str = ""
    note: str = ""
    parent_version_id: int | None = None
    source: str = "manual"
    source_ref_id: str | int | None = None
    set_head: bool = True
    allow_duplicate: bool = False


class BranchBody(BaseModel):
    set_head: bool = True


@router.get("/prompts")
def list_prompts(
    query: str | None = None,
    tag: str | None = None,
    include_archived: bool = False,
    limit: int = 50,
    offset: int = 0,
    conn=Depends(get_conn),
):
    return prompts_svc.list_prompts(
        conn,
        query=query,
        tag=tag,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )


@router.post("/prompts", status_code=201)
def create_prompt(body: PromptCreate, conn=Depends(get_conn)):
    return prompts_svc.create_prompt(
        conn,
        title=body.title,
        tags=body.tags,
        description=body.description,
        positive=body.positive,
        negative=body.negative,
        note=body.note,
    )


@router.get("/prompts/{prompt_id}")
def get_prompt(prompt_id: int, conn=Depends(get_conn)):
    return prompts_svc.get_prompt_detail(conn, prompt_id)


@router.patch("/prompts/{prompt_id}")
def patch_prompt(prompt_id: int, body: PromptPatch, conn=Depends(get_conn)):
    return prompts_svc.update_prompt(
        conn,
        prompt_id,
        title=body.title,
        description=body.description,
        tags=body.tags,
        archived=body.archived,
    )


@router.get("/prompts/{prompt_id}/versions/{version_id}")
def get_version(prompt_id: int, version_id: int, conn=Depends(get_conn)):
    versions_svc.get_prompt_row(conn, prompt_id)
    row = versions_svc.get_version_row(conn, prompt_id, version_id)
    return versions_svc.version_row_to_dict(row)


@router.post("/prompts/{prompt_id}/versions", status_code=201)
def create_version(prompt_id: int, body: VersionCreate, conn=Depends(get_conn)):
    version = versions_svc.create_version(
        conn,
        prompt_id,
        positive=body.positive,
        negative=body.negative,
        note=body.note,
        parent_version_id=body.parent_version_id,
        source=body.source,
        source_ref_id=body.source_ref_id,
        set_head=body.set_head,
        allow_duplicate=body.allow_duplicate,
        validate_parent=True,
    )
    prow = versions_svc.get_prompt_row(conn, prompt_id)
    return {
        "version": version,
        "prompt": prompts_svc.prompt_row_to_dict(prow),
        "head_version_id": prow["head_version_id"],
    }


@router.post("/prompts/{prompt_id}/versions/{version_id}/rollback")
def rollback_version(prompt_id: int, version_id: int, conn=Depends(get_conn)):
    return versions_svc.rollback_head(conn, prompt_id, version_id)


@router.post("/prompts/{prompt_id}/versions/{version_id}/branch", status_code=201)
def branch_version(prompt_id: int, version_id: int, body: BranchBody | None = None, conn=Depends(get_conn)):
    set_head = True if body is None else bool(body.set_head)
    version = versions_svc.branch_version(conn, prompt_id, version_id, set_head=set_head)
    prow = versions_svc.get_prompt_row(conn, prompt_id)
    return {
        "version": version,
        "prompt": prompts_svc.prompt_row_to_dict(prow),
        "head_version_id": prow["head_version_id"],
    }


@router.get("/prompts/{prompt_id}/diff")
def prompt_diff(
    prompt_id: int,
    from_id: int = Query(..., alias="from"),
    to_id: int = Query(..., alias="to"),
    conn=Depends(get_conn),
):
    return versions_svc.diff_versions(conn, prompt_id, from_id, to_id)
