"""对话改写路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from ..services import chat as chat_svc
from .deps import get_conn, get_settings

router = APIRouter(prefix="/api")


class ThreadCreate(BaseModel):
    base_version_id: int | None = None


class MessageCreate(BaseModel):
    content: str
    base_version_id: int | None = None
    model_key: str | None = None


class AdoptBody(BaseModel):
    positive: str | None = None
    negative: str | None = None
    note: str | None = None
    set_head: bool = True


@router.get("/prompts/{prompt_id}/threads")
def list_threads(prompt_id: int, conn=Depends(get_conn)):
    return chat_svc.list_threads(conn, prompt_id)


@router.post("/prompts/{prompt_id}/threads", status_code=201)
def create_thread(prompt_id: int, body: ThreadCreate | None = None, conn=Depends(get_conn)):
    base_version_id = body.base_version_id if body else None
    return chat_svc.create_thread(conn, prompt_id, base_version_id)


@router.get("/threads/{thread_id}/messages")
def list_messages(thread_id: int, conn=Depends(get_conn)):
    return chat_svc.list_messages(conn, thread_id)


@router.delete("/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: int, conn=Depends(get_conn)):
    chat_svc.delete_thread(conn, thread_id)
    return Response(status_code=204)


@router.post("/threads/{thread_id}/messages")
def post_message(thread_id: int, body: MessageCreate, conn=Depends(get_conn), settings=Depends(get_settings)):
    return chat_svc.post_message(
        settings,
        conn,
        thread_id,
        body.content,
        base_version_id=body.base_version_id,
        model_key=body.model_key,
    )


@router.post("/chat/messages/{message_id}/adopt", status_code=201)
def adopt_message(message_id: int, body: AdoptBody | None = None, conn=Depends(get_conn)):
    body = body or AdoptBody()
    return chat_svc.adopt_message(
        conn,
        message_id,
        positive=body.positive,
        negative=body.negative,
        note=body.note,
        set_head=body.set_head,
    )
