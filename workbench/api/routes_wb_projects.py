"""工作台接口：项目与文件夹（A1–A11）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..services import wb_projects as svc
from .actor import Actor, get_actor
from .deps import get_conn, get_settings

router = APIRouter(prefix="/api/wb")


class NameBody(BaseModel):
    name: str | None = None


@router.get("/projects")
def list_projects(
    include_deleted: bool = False,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_projects(conn, settings, actor, include_deleted=include_deleted)


@router.post("/projects", status_code=201)
def create_project(
    body: NameBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.create_project(conn, settings, actor, body.name)


@router.get("/projects/{pid}")
def get_project(
    pid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_project(conn, settings, pid)


@router.patch("/projects/{pid}")
def patch_project(
    pid: int,
    body: NameBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.patch_project(conn, settings, actor, pid, body.name)


@router.delete("/projects/{pid}")
def delete_project(
    pid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.delete_project(conn, settings, actor, pid)


@router.get("/projects/{pid}/folders")
def list_folders(
    pid: int,
    name: str | None = None,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_folders(conn, settings, pid, name=name)


@router.post("/projects/{pid}/folders", status_code=201)
def create_folder(
    pid: int,
    body: NameBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.create_folder(conn, settings, actor, pid, body.name)


@router.get("/folders/{fid}")
def get_folder(
    fid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_folder(conn, settings, fid)


@router.patch("/folders/{fid}")
def patch_folder(
    fid: int,
    body: NameBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.patch_folder(conn, settings, actor, fid, body.name)


@router.delete("/folders/{fid}")
def delete_folder(
    fid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.delete_folder(conn, settings, actor, fid)


@router.get("/folders/{fid}/counts")
def folder_counts(
    fid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.folder_counts_response(conn, settings, fid)
