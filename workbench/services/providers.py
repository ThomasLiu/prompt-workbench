"""TODO: 服务商服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def list_templates(): _todo()

def list_providers(conn, settings): _todo()

def create_provider(conn, settings, body): _todo()

def patch_provider(conn, settings, pid, fields): _todo()

def put_provider_key(conn, settings, pid, api_key, run_test_pull=None): _todo()

def delete_provider_key(conn, settings, pid): _todo()

def test_provider(conn, settings, pid): _todo()

def pull_provider(conn, settings, pid): _todo()

def list_candidates(conn, settings, pid, only='image'): _todo()

def import_models(conn, settings, pid, body): _todo()

def set_model_enabled(conn, settings, key, enabled): _todo()

def test_model(conn, settings, key): _todo()

