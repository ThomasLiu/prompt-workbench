"""工作台接口：本机设置（B1–B3，仅主人）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel

from ..services import wb_settings as svc
from .actor import Actor
from .deps import get_conn, get_settings, require_owner_dep

router = APIRouter(prefix="/api/wb")


class ChatAssistantBody(BaseModel):
    name: str | None = None


class FinalizeGrantsBody(BaseModel):
    mode: str | None = None
    bots: list[str] | None = None


@router.get("/settings")
def get_settings_wb(
    history_limit: int = 50,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.get_settings_payload(conn, history_limit=history_limit)


@router.put("/settings/chat-assistant")
def put_chat_assistant(
    body: ChatAssistantBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.set_chat_assistant(conn, body.name)


@router.put("/settings/finalize-grants")
def put_finalize_grants(
    body: FinalizeGrantsBody,
    actor: Actor = Depends(require_owner_dep),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.set_finalize_grants(conn, body.mode, body.bots)
