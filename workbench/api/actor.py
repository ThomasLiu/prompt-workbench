"""身份解析与权限守卫（item 472 通用工作台）。

- 请求头 `X-WB-Bot: <bot 名称>`：不带 = 主人（浏览器）；带 = 该名称的 Orca bot。
- 这是合作式标识（本机信任边界内不做账号级鉴权，需求 H11 / 技术方案 D9）。
- 主人专属接口 → 403 `owner_only`；未授权 bot 定稿 → 403 `finalize_not_authorized`；
  非对话助手 bot 发对话 → 403 `not_chat_assistant`；主人调 bot 专属接口 → 403 `bot_identity_required`。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from fastapi import Request

from ..api.errors import ApiError
from ..services.audit import get_setting

OWNER_NAME = "主人"
SETTING_CHAT_ASSISTANT = "wb_chat_assistant"
SETTING_FINALIZE_GRANTS = "wb_finalize_grants"
DEFAULT_GRANTS: dict = {"mode": "none", "bots": []}


@dataclass
class Actor:
    kind: str  # "owner" | "bot"
    name: str

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "name": self.name}


def get_actor(request: Request) -> Actor:
    """FastAPI 依赖：按 X-WB-Bot 头解析请求身份。"""
    raw = request.headers.get("x-wb-bot")
    if raw is None:
        return Actor(kind="owner", name=OWNER_NAME)
    text = str(raw)
    # Starlette 以 latin-1 解码请求头字节；若客户端按 UTF-8 发送中文 bot 名，这里回译为 UTF-8
    try:
        text = text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    name = text.strip()
    if not name or len(name) > 50 or any(ord(c) < 32 for c in name):
        raise ApiError(
            400,
            "invalid_bot_header",
            "X-WB-Bot 请求头非法：需为 1–50 个字符、不含控制字符",
            {"header": "X-WB-Bot"},
        )
    return Actor(kind="bot", name=name)


def require_owner(actor: Actor, endpoint: str = "") -> None:
    if actor.kind == "bot":
        raise ApiError(
            403,
            "owner_only",
            "该操作仅主人可在本机页面执行（Orca bot 不可调用）",
            {"endpoint": endpoint, "actor": actor.as_dict()},
        )


def require_bot(actor: Actor, endpoint: str = "") -> None:
    if actor.kind != "bot":
        raise ApiError(
            403,
            "bot_identity_required",
            "该操作仅 Orca bot 可执行（需带 X-WB-Bot 请求头）",
            {"endpoint": endpoint, "actor": actor.as_dict()},
        )


def get_chat_assistant_name(conn: sqlite3.Connection) -> str | None:
    setting = get_setting(conn, SETTING_CHAT_ASSISTANT, None)
    if isinstance(setting, dict):
        name = setting.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def require_assistant(actor: Actor, conn: sqlite3.Connection, endpoint: str = "") -> str:
    """仅当前设置的对话助手 bot 可作助手回帖；否则 403 not_chat_assistant。"""
    assistant = get_chat_assistant_name(conn)
    if actor.kind != "bot" or not assistant or actor.name != assistant:
        raise ApiError(
            403,
            "not_chat_assistant",
            "只有当前设置的对话助手可以向文件夹会话回帖",
            {"endpoint": endpoint, "actor": actor.as_dict(), "assistant_set": bool(assistant)},
        )
    return assistant


def can_bot_finalize(conn: sqlite3.Connection, bot_name: str) -> bool:
    grants = get_setting(conn, SETTING_FINALIZE_GRANTS, DEFAULT_GRANTS) or {}
    if not isinstance(grants, dict):
        grants = DEFAULT_GRANTS
    mode = grants.get("mode", "none")
    if mode == "all":
        return bool(bot_name)
    if mode == "list":
        return bot_name in [str(b).strip() for b in (grants.get("bots") or [])]
    return False


def require_finalize_permission(actor: Actor, conn: sqlite3.Connection) -> str:
    """返回允许定稿的主体类型（owner / bot）；未授权 bot → 403 finalize_not_authorized。"""
    if actor.kind == "owner":
        return "owner"
    if can_bot_finalize(conn, actor.name):
        return "bot"
    raise ApiError(
        403,
        "finalize_not_authorized",
        "该 Orca bot 未被授权定稿；请主人在「本机设置 → 定稿授权」中授权",
        {"actor": actor.name},
    )
