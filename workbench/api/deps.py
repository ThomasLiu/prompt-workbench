"""路由共享依赖（含前置身份守卫：在 FastAPI/Pydantic 参数校验之前执行）。"""

from __future__ import annotations

from fastapi import Depends, Request

from ..config import Settings
from ..db import connect


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_paid(request: Request):
    return request.app.state.paid


def get_conn(request: Request):
    settings: Settings = request.app.state.settings
    conn = connect(settings)
    try:
        yield conn
    finally:
        conn.close()


def get_queue(request: Request):
    return getattr(request.app.state, "queue", None)


def get_origin(request: Request) -> str:
    """服务自身回环 origin（用于对话助手投递正文中的接口地址）。"""
    return str(getattr(request.app.state, "wb_origin", "http://127.0.0.1:8765"))


def get_actor(request: Request):
    from .actor import get_actor as _get_actor

    return _get_actor(request)


def require_owner_dep(actor=Depends(get_actor)):
    """路由级前置守卫：非主人（bot）在参数校验前即 403 owner_only。"""
    from .actor import require_owner

    require_owner(actor)
    return actor


def require_bot_dep(actor=Depends(get_actor)):
    """路由级前置守卫：仅 bot 可调（主人 → 403 bot_identity_required）。"""
    from .actor import require_bot

    require_bot(actor)
    return actor


def require_finalize_dep(actor=Depends(get_actor), conn=Depends(get_conn)):
    """路由级前置守卫：定稿/取消定稿/批量定稿仅主人或经授权 bot。"""
    from .actor import require_finalize_permission

    require_finalize_permission(actor, conn)
    return actor


def require_chat_post_dep(actor=Depends(get_actor), conn=Depends(get_conn)):
    """C2 前置守卫：bot 必须是当前对话助手；主人放行（后续参数校验由路由做）。"""
    from .actor import require_assistant

    if actor.kind == "bot":
        require_assistant(actor, conn, "POST /api/wb/folders/{fid}/messages")
    return actor
