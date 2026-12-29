"""模型配置、能力指派与密钥管理路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel

from ..services import models as models_svc
from .deps import get_conn, get_paid, get_settings

router = APIRouter(prefix="/api")


class EnableBody(BaseModel):
    enabled: bool


class SecretBody(BaseModel):
    value: str
    secret_name: str | None = None


@router.get("/models")
def list_models(conn=Depends(get_conn), settings=Depends(get_settings)):
    return models_svc.list_models(conn, secrets=settings.secrets)


@router.get("/models/{key}")
def get_model(key: str, conn=Depends(get_conn), settings=Depends(get_settings)):
    return models_svc.get_model(conn, key, secrets=settings.secrets)


@router.post("/models", status_code=201)
def create_model(body: dict[str, Any] = Body(...), conn=Depends(get_conn), settings=Depends(get_settings)):
    return models_svc.create_model(conn, body, secrets=settings.secrets)


@router.put("/models/{key}")
def update_model(key: str, body: dict[str, Any] = Body(...), conn=Depends(get_conn), settings=Depends(get_settings)):
    return models_svc.update_model(conn, key, body, secrets=settings.secrets)


@router.post("/models/{key}/default")
def set_default(key: str, conn=Depends(get_conn), settings=Depends(get_settings)):
    return models_svc.set_default_model(conn, key, secrets=settings.secrets)


@router.post("/models/{key}/test")
def test_model(key: str, conn=Depends(get_conn), paid=Depends(get_paid), settings=Depends(get_settings)):
    return models_svc.test_model(conn, paid, key, settings=settings)


@router.post("/models/{key}/disable")
def disable_model(key: str, body: EnableBody, conn=Depends(get_conn), settings=Depends(get_settings)):
    return models_svc.set_model_enabled(conn, key, body.enabled, secrets=settings.secrets)


@router.put("/models/{key}/secret")
def set_secret(key: str, body: SecretBody, conn=Depends(get_conn), settings=Depends(get_settings)):
    return models_svc.set_model_secret(conn, settings, key, body.value, secret_name=body.secret_name)


@router.delete("/models/{key}/secret")
def delete_secret(
    key: str,
    secret_name: str | None = None,
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return models_svc.delete_model_secret(conn, settings, key, secret_name=secret_name)


# ---- 能力指派（按能力选模型） ----
@router.get("/capabilities")
def list_capabilities(conn=Depends(get_conn), settings=Depends(get_settings)):
    return {"capabilities": models_svc.list_capabilities(conn, secrets=settings.secrets)}


class CapabilityBody(BaseModel):
    model_key: str | None = None


@router.put("/capabilities/{capability}")
def set_capability(
    capability: str,
    body: CapabilityBody,
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return models_svc.set_capability_model(conn, capability, body.model_key, secrets=settings.secrets)
