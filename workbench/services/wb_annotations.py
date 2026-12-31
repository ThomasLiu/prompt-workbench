"""TODO: 批注服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def list_for_image(conn, settings, iid): _todo()

def create_annotation(conn, settings, iid, actor, body): _todo()

def patch_annotation(conn, settings, aid, actor, fields): _todo()

def delete_annotation(conn, settings, aid, actor): _todo()

