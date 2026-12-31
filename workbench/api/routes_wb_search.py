"""工作台接口：全局搜索（G1）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from ..services import wb_search as svc
from .actor import Actor, get_actor
from .deps import get_conn, get_settings

router = APIRouter(prefix="/api/wb")


@router.get("/search")
def search(
    q: str | None = None,
    project: int | None = None,
    folder: int | None = None,
    model: str | None = None,
    tag: str | None = None,
    by: str | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    status: str | None = None,
    sort: str | None = None,
    group: int | None = None,
    limit: int = 50,
    offset: int = 0,
    actor: Actor = Depends(get_actor),
    conn=Depends(get_conn),
    settings=Depends(get_settings),
):
    return svc.search(
        conn,
        settings,
        {
            "q": q,
            "project": project,
            "folder": folder,
            "model": model,
            "tag": tag,
            "by": by,
            "from": from_,
            "to": to,
            "status": status,
            "sort": sort,
            "group": group,
            "limit": limit,
            "offset": offset,
        },
        actor,
    )
