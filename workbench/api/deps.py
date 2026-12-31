"""路由共享依赖。"""

from __future__ import annotations

from fastapi import Request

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
