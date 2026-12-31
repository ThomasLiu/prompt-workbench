"""工作台接口：服务商与模型（I1–I12，全部仅主人）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from ..services import providers as svc
from .actor import Actor, get_actor, require_owner
from .deps import get_conn, get_settings

router = APIRouter(prefix="/api/wb")


class ProviderCreateBody(BaseModel):
    template: str | None = None
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    run_test_pull: bool | None = None


class ProviderPatchBody(BaseModel):
    name: str | None = None
    base_url: str | None = None
    enabled: bool | None = None


class KeyBody(BaseModel):
    api_key: str | None = None
    run_test_pull: bool | None = None


class SelectionBody(BaseModel):
    remote_id: str | None = None
    display_name: str | None = None
    capabilities: dict[str, Any] | None = None


class ImportBody(BaseModel):
    selections: list[SelectionBody] | None = None
    enable: bool | None = None


class EnableModelBody(BaseModel):
    enabled: bool


@router.get("/providers/templates")
def list_templates(
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "GET /api/wb/providers/templates")
    return svc.list_templates()


@router.get("/providers")
def list_providers(
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "GET /api/wb/providers")
    return svc.list_providers(conn, settings)


@router.post("/providers", status_code=201)
def create_provider(
    body: ProviderCreateBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "POST /api/wb/providers")
    return svc.create_provider(conn, settings, body.model_dump())


@router.patch("/providers/{pid}")
def patch_provider(
    pid: int,
    body: ProviderPatchBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "PATCH /api/wb/providers/{pid}")
    return svc.patch_provider(conn, settings, pid, body.model_dump(exclude_unset=True))


@router.put("/providers/{pid}/key")
def put_provider_key(
    pid: int,
    body: KeyBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "PUT /api/wb/providers/{pid}/key")
    return svc.put_provider_key(conn, settings, pid, body.api_key, body.run_test_pull)


@router.delete("/providers/{pid}/key")
def delete_provider_key(
    pid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "DELETE /api/wb/providers/{pid}/key")
    return svc.delete_provider_key(conn, settings, pid)


@router.post("/providers/{pid}/test")
def test_provider(
    pid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "POST /api/wb/providers/{pid}/test")
    return svc.test_provider(conn, settings, pid)


@router.post("/providers/{pid}/pull")
def pull_provider(
    pid: int,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "POST /api/wb/providers/{pid}/pull")
    return svc.pull_provider(conn, settings, pid)


@router.get("/providers/{pid}/candidates")
def list_candidates(
    pid: int,
    only: str = "image",
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "GET /api/wb/providers/{pid}/candidates")
    return svc.list_candidates(conn, settings, pid, only=only)


@router.post("/providers/{pid}/models")
def import_models(
    pid: int,
    body: ImportBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "POST /api/wb/providers/{pid}/models")
    return svc.import_models(conn, settings, pid, body.model_dump())


@router.post("/models/{key}/enable")
def enable_model(
    key: str,
    body: EnableModelBody,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "POST /api/wb/models/{key}/enable")
    return svc.set_model_enabled(conn, settings, key, bool(body.enabled))


@router.post("/models/{key}/test")
def test_model(
    key: str,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    require_owner(actor, "POST /api/wb/models/{key}/test")
    return svc.test_model(conn, settings, key)
