"""TODO: 使用流水与核算服务（T2-1 实现；T2-0 契约冻结占位）。"""

from __future__ import annotations

from typing import Any

from ..api.errors import ApiError


def _todo():
    raise ApiError(501, "not_implemented", "接口契约已冻结，实现进行中")


def list_ledger(conn, filters, limit=50, offset=0): _todo()

def usage_summary(conn, filters): _todo()

def ledger_sync_batch(conn, gid): _todo()

def ledger_ensure_row(conn, gid): _todo()

