"""TODO: 图片卡/详情服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def list_images(conn, settings, query, actor): _todo()

def get_image_detail(conn, settings, iid, actor): _todo()

def image_file_response(conn, settings, iid): _todo()

