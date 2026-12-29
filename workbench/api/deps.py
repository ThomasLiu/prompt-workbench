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
