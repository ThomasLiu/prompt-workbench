"""TODO: 评审请求服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def create_review_request(conn, settings, actor, body, origin=''): _todo()

def get_review_request(conn, settings, rrid): _todo()

def overlay_response_by_item(conn, settings, rrid, seq): _todo()

def overlay_response_for_image(conn, settings, iid, review_request_id=None): _todo()

