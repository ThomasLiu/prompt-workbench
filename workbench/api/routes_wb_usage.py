"""工作台接口：使用历史与五维核算（H1–H2）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from ..services import wb_usage as svc
from .actor import Actor, get_actor
from .deps import get_conn, get_settings

router = APIRouter(prefix="/api/wb")


def _filters(project, folder, model, by, from_, to, status):
    return {
        "project": project,
        "folder": folder,
        "model": model,
        "by": by,
        "from": from_,
        "to": to,
        "status": status,
    }


@router.get("/usage/ledger")
def usage_ledger(
    project: int | None = None,
    folder: int | None = None,
    model: str | None = None,
    by: str | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    status: str | None = None,
    group: int | None = None,
    limit: int = 50,
    offset: int = 0,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.list_ledger(
        conn,
        _filters(project, folder, model, by, from_, to, status) | {"group": group},
        limit=limit,
        offset=offset,
    )


@router.get("/usage/summary")
def usage_summary(
    project: int | None = None,
    folder: int | None = None,
    model: str | None = None,
    by: str | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    status: str | None = None,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.usage_summary(conn, _filters(project, folder, model, by, from_, to, status))
