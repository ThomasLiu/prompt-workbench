"""工作台自有额度设置与用量查询路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from ..services import quota as quota_svc
from .deps import get_conn

router = APIRouter(prefix="/api")


@router.get("/system/quota")
def get_quota(conn=Depends(get_conn)):
    return quota_svc.quota_status(conn)


@router.put("/system/quota")
def put_quota(body: dict[str, Any] = Body(...), conn=Depends(get_conn)):
    quota_svc.update_quota_config(conn, body)
    return quota_svc.quota_status(conn)
