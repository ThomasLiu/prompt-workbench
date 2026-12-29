"""上传与反推提示词路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..config import Settings
from ..db import connect
from ..services import images as images_svc
from ..services import img2prompt as i2p_svc
from ..util import safe_join_inside
from .deps import get_conn, get_settings
from .errors import ApiError, not_found

router = APIRouter(prefix="/api")


class Img2PromptCreate(BaseModel):
    upload_id: int
    style: str
    extra_instruction: str | None = ""
    model_key: str | None = None
    vlm_key: str | None = None


class Img2PromptAdopt(BaseModel):
    target: str
    title: str | None = None
    tags: list[str] | None = None
    prompt_id: int | None = None
    parent_version_id: int | None = None
    positive: str | None = None
    negative: str | None = None
    note: str | None = None
    set_head: bool = True


@router.post("/uploads", status_code=201)
def upload_file(
    file: UploadFile = File(...),
    purpose: str = Form(...),
    conn=Depends(get_conn),
    settings: Settings = Depends(get_settings),
):
    max_bytes = int(settings.config.get("upload_max_bytes", 10 * 1024 * 1024))
    content = file.file.read(max_bytes + 1)
    created, dedup = images_svc.create_upload(conn, settings, file.filename or "", content, purpose)
    out = dict(created)
    out["deduplicated"] = dedup
    return out


@router.get("/uploads/{upload_id}/file")
def get_upload_file(upload_id: int, conn=Depends(get_conn), settings: Settings = Depends(get_settings)):
    row = images_svc.get_upload(conn, upload_id)
    try:
        path = safe_join_inside(settings.home, str(row["rel_path"]))
    except ValueError:
        raise ApiError(400, "invalid_path", "文件路径越界")
    if not path.is_file():
        raise not_found("上传文件已丢失", "upload_file_missing")
    return FileResponse(
        str(path),
        media_type=str(row["mime"] or "application/octet-stream"),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.post("/img2prompt", status_code=202)
def create_img2prompt(
    body: Img2PromptCreate,
    background_tasks: BackgroundTasks,
    conn=Depends(get_conn),
    settings: Settings = Depends(get_settings),
):
    run = i2p_svc.create_run(
        settings,
        conn,
        upload_id=body.upload_id,
        style=body.style,
        extra_instruction=body.extra_instruction or "",
        vlm_key=body.vlm_key,
        model_key=body.model_key,
    )
    background_tasks.add_task(i2p_svc.process_run, settings, run["run_id"])
    return {"run_id": run["run_id"], "status": "queued", "upload_id": run["upload_id"], "style": run["style"]}


@router.get("/img2prompt/history")
def img2prompt_history(limit: int = 20, conn=Depends(get_conn)):
    return i2p_svc.history(conn, limit=limit)


@router.get("/img2prompt/{run_id}")
def get_img2prompt(run_id: int, conn=Depends(get_conn)):
    return i2p_svc.get_run(conn, run_id)


@router.post("/img2prompt/{run_id}/adopt", status_code=201)
def adopt_img2prompt(run_id: int, body: Img2PromptAdopt, conn=Depends(get_conn)):
    return i2p_svc.adopt_run(conn, run_id, body.model_dump())
