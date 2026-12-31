"""TODO: 会话/草稿/敲定服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def list_messages(conn, settings, fid, after_id=None, before_id=None, limit=100): _todo()

def post_message(conn, settings, fid, actor, body, origin=''): _todo()

def retry_message(conn, settings, fid, mid, actor, origin=''): _todo()

def list_drafts(conn, settings, fid, status=None): _todo()

def patch_draft(conn, settings, did, actor, fields): _todo()

def discard_draft(conn, settings, did, actor): _todo()

def finalize_draft(conn, settings, fid, actor, draft_id): _todo()

def list_versions(conn, settings, fid): _todo()

def current_version(conn, settings, fid): _todo()

def get_version(conn, settings, vid): _todo()

