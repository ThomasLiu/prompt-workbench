"""TODO: 标记/审阅/定稿服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def set_good(conn, settings, iid, actor, good, note): _todo()

def review_request_mark(conn, settings, iid, actor, note): _todo()

def review_withdraw(conn, settings, iid, actor): _todo()

def review_seen(conn, settings, iid, actor): _todo()

def review_return(conn, settings, iid, actor, note): _todo()

def pending_review(conn, settings, actor, project_id=None, folder_id=None): _todo()

def finalize_image(conn, settings, iid, actor): _todo()

def unfinalize_image(conn, settings, iid, actor): _todo()

def finalize_batch(conn, settings, actor, image_ids): _todo()

def unfinalize_batch(conn, settings, actor, image_ids): _todo()

def list_finalized(conn, settings, fid, actor, limit=50, offset=0): _todo()

