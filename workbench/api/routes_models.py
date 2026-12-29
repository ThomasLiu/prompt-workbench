"""模型配置路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel

from ..services import models as models_svc
from .deps import get_conn, get_paid

router = APIRouter(prefix="/api")


class EnableBody(BaseModel):
    enabled: bool


@router.get("/models")
def list_models(conn=Depends(get_conn)):
    return models_svc.list_models(conn)


@router.get("/models/{key}")
def get_model(key: str, conn=Depends(get_conn)):
    return models_svc.get_model(conn, key)


@router.post("/models", status_code=201)
def create_model(body: dict[str, Any] = Body(...), conn=Depends(get_conn)):
    return models_svc.create_model(conn, body)


@router.put("/models/{key}")
def update_model(key: str, body: dict[str, Any] = Body(...), conn=Depends(get_conn)):
    return models_svc.update_model(conn, key, body)


@router.post("/models/{key}/default")
def set_default(key: str, conn=Depends(get_conn)):
    return models_svc.set_default_model(conn, key)


@router.post("/models/{key}/test")
def test_model(key: str, conn=Depends(get_conn), paid=Depends(get_paid)):
    return models_svc.test_model(conn, paid, key)


@router.post("/models/{key}/disable")
def disable_model(key: str, body: EnableBody, conn=Depends(get_conn)):
    return models_svc.set_model_enabled(conn, key, body.enabled)
