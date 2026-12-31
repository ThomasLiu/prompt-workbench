"""TODO: 本机设置服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def get_settings_payload(conn, history_limit=50): _todo()

def set_chat_assistant(conn, name): _todo()

def set_finalize_grants(conn, mode, bots=None): _todo()

