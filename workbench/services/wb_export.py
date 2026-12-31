"""TODO: 导出与下载服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def download_image(conn, settings, iid, actor): _todo()

def export_finalized_zip(conn, settings, fid, actor): _todo()

