"""TODO: 生成组/批次服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def list_panel_models(conn, settings): _todo()

def get_generation_panel(conn, settings, fid, based_on_image_id=None): _todo()

def get_generation_defaults(conn, settings, fid): _todo()

def estimate_group(conn, settings, fid, body): _todo()

def submit_group(conn, settings, fid, actor, body, queue=None): _todo()

def list_groups(conn, settings, fid, limit=50, offset=0): _todo()

def get_group_detail(conn, settings, gid): _todo()

def group_progress(conn, settings, gid): _todo()

def get_batch_detail(conn, settings, gid): _todo()

def list_batches(conn, settings, folder_id=None, group_id=None, model_key=None, status=None, limit=50, offset=0): _todo()

def images_batch(conn, settings, ids, actor): _todo()

