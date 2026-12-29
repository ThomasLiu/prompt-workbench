"""对话改写服务（§6.1–§6.2）：线程/消息、系统提示词、候选 diff、采纳（只增版本）。"""

from __future__ import annotations

import copy
import json
import sqlite3
from typing import Any

from ..api.errors import ApiError, bad_request, conflict, not_found, unprocessable
from ..config import Settings
from ..db import tx
from ..llm.base import LLMError
from ..llm.openai_compat import make_rewrite_adapter
from ..util import now_iso, redact
from . import models as models_svc
from . import quota as quota_svc
from . import versions as versions_svc
from .audit import audit_event
from .diffing import diff_fields
from .llm_json import extract_json_object

SYSTEM_PROMPT_TEMPLATE = """你是「提示词工作台」的提示词改写助手。你的唯一任务是按用户指令修改用户给出的提示词草稿，并说明改动。
规则：
1. 只根据用户指令修改；不得新增用户未提及、原文中也不存在的具体事实（人物名、服饰、道具、数字、文字、地点、品牌）。
2. 默认保持原文语言与写法风格（标签式/自然语言）；用户要求切换语言或风格时才切换。
3. 保留原文中未涉及修改的所有具体细节、顺序与权重符号（如 (xxx:1.2)）。
4. 如需澄清才能改，不要猜：把 positive/negative/note 置为 null，在 reply 里用一句中文提问。
5. 绝不输出与现版本无关的整段重写；改动应最小化。
6. 只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字：
{"reply":"一句中文说明改了什么（≤50字）","positive":"改写后的正向提示词，或 null","negative":"改写后的负向提示词；原文为空且未涉及时输出空字符串","note":"可选的版本备注（≤30字），或空字符串"}
目标模型语境（仅作风格参考，不要写进输出）：{{model_hint}}"""

RETRY_HINT = "\n\n上次输出不是合法 JSON。请只输出一个 JSON 对象，不要 Markdown 代码块或额外文字。"


def _model_hint(conn: sqlite3.Connection, model: dict[str, Any] | None = None) -> str:
    if model is None:
        model = models_svc.get_default_model(conn)
    caps = (model or {}).get("capabilities") or {}
    hints: list[str] = []
    lang = caps.get("language_hint")
    if lang == "zh_natural":
        hints.append("该模型吃中文自然语言")
    elif lang == "en_natural":
        hints.append("该模型吃英文自然语言")
    elif lang == "en_tags":
        hints.append("该模型吃英文 tag")
    if caps.get("supports_negative") is False and model and model.get("backend_kind") in models_svc.IMAGE_BACKEND_KINDS:
        hints.append("不支持负向提示词（negative 不会发送）")
    if model:
        hints.append("默认模型：%s" % (model.get("display_name") or model.get("key")))
    return "；".join(hints) or "未指定"


def build_system_prompt(settings: Settings, conn: sqlite3.Connection, model: dict[str, Any] | None = None) -> str:
    custom = str(settings.config.get("llm_system_prompt") or "").strip()
    template = custom or SYSTEM_PROMPT_TEMPLATE
    if "{{model_hint}}" in template:
        return template.replace("{{model_hint}}", _model_hint(conn, model))
    return template + "\n目标模型语境（仅作风格参考，不要写进输出）：" + _model_hint(conn, model)


def thread_row_to_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": int(d["id"]),
        "prompt_id": int(d["prompt_id"]),
        "title": d["title"],
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def create_thread(conn: sqlite3.Connection, prompt_id: int, base_version_id: int | None = None) -> dict[str, Any]:
    prow = versions_svc.get_prompt_row(conn, prompt_id)
    bv = base_version_id if base_version_id is not None else prow["head_version_id"]
    if bv is not None:
        versions_svc.get_version_row(conn, prompt_id, int(bv))
    count = int(conn.execute("SELECT COUNT(*) AS c FROM chat_threads WHERE prompt_id=?", (int(prompt_id),)).fetchone()["c"])
    ts = now_iso()
    title = "对话 %d" % (count + 1)
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO chat_threads(prompt_id, title, created_at, updated_at) VALUES (?,?,?,?)",
            (int(prompt_id), title, ts, ts),
        )
        tid = int(cur.lastrowid)
        audit_event(conn, "chat_thread", tid, "thread.create", {"thread_id": tid, "prompt_id": int(prompt_id)})
    row = conn.execute("SELECT * FROM chat_threads WHERE id=?", (tid,)).fetchone()
    out = thread_row_to_dict(row)
    out["base_version_id"] = int(bv) if bv is not None else None
    return out


def list_threads(conn: sqlite3.Connection, prompt_id: int) -> list[dict[str, Any]]:
    from .prompts import _threads_for_prompt

    versions_svc.get_prompt_row(conn, prompt_id)
    return _threads_for_prompt(conn, prompt_id)


def _message_rows(conn: sqlite3.Connection, thread_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT m.*, v.version_no AS base_version_no, av.version_no AS adopted_version_no
           FROM chat_messages m
           LEFT JOIN prompt_versions v ON v.id = m.base_version_id
           LEFT JOIN prompt_versions av ON av.id = m.adopted_version_id
           WHERE m.thread_id=? ORDER BY m.id ASC""",
        (int(thread_id),),
    ).fetchall()


def message_row_to_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    reply = None
    suggested = None
    if d.get("role") == "assistant":
        parsed = extract_json_object(d.get("content") or "")
        if isinstance(parsed, dict):
            reply = parsed.get("reply")
        suggested = {
            "positive": d.get("suggested_positive"),
            "negative": d.get("suggested_negative"),
            "note": d.get("suggested_note"),
        }
    return {
        "id": int(d["id"]),
        "thread_id": int(d["thread_id"]),
        "role": d["role"],
        "content": d.get("content") or "",
        "reply": reply,
        "suggested": suggested,
        "base_version_id": d.get("base_version_id"),
        "base_version_no": d.get("base_version_no"),
        "llm_provider": d.get("llm_provider"),
        "llm_model": d.get("llm_model"),
        "tokens_in": d.get("tokens_in"),
        "tokens_out": d.get("tokens_out"),
        "cost_cny": float(d.get("cost_cny") or 0),
        "error": d.get("error"),
        "adopted_version_id": d.get("adopted_version_id"),
        "adopted_version_no": d.get("adopted_version_no"),
        "created_at": d.get("created_at"),
    }


def list_messages(conn: sqlite3.Connection, thread_id: int) -> list[dict[str, Any]]:
    row = conn.execute("SELECT * FROM chat_threads WHERE id=?", (int(thread_id),)).fetchone()
    if not row:
        raise not_found("对话线程不存在", "thread_not_found")
    return [message_row_to_dict(r) for r in _message_rows(conn, thread_id)]


def delete_thread(conn: sqlite3.Connection, thread_id: int) -> None:
    row = conn.execute("SELECT * FROM chat_threads WHERE id=?", (int(thread_id),)).fetchone()
    if not row:
        raise not_found("对话线程不存在", "thread_not_found")
    with tx(conn):
        conn.execute("DELETE FROM chat_threads WHERE id=?", (int(thread_id),))
        audit_event(
            conn,
            "chat_thread",
            thread_id,
            "thread.delete",
            {"thread_id": int(thread_id), "prompt_id": int(row["prompt_id"])},
        )


def _normalize_rewrite(parsed: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(parsed, dict) or "reply" not in parsed or "positive" not in parsed:
        return None
    reply = parsed.get("reply")
    if not isinstance(reply, str):
        return None
    pos = parsed.get("positive")
    if pos is not None and not isinstance(pos, str):
        return None
    if isinstance(pos, str) and not pos.strip():
        pos = None
    neg = parsed.get("negative")
    if neg is not None and not isinstance(neg, str):
        return None
    note = parsed.get("note")
    if note is not None and not isinstance(note, str):
        return None
    return {"reply": reply.strip(), "positive": pos, "negative": neg, "note": note or ""}


def _build_context_messages(
    rows: list[sqlite3.Row],
    new_content: str,
    version_row: sqlite3.Row,
    context_turns: int,
) -> list[dict[str, Any]]:
    """由历史消息 + 本次用户输入组装上下文；本次输入先不落库（失败/超时不残留 user 行）。"""
    rows = list(rows)[-max(1, int(context_turns)) :]
    messages: list[dict[str, Any]] = []

    def _push(role: str, text: str) -> None:
        if not text:
            return
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"] += "\n\n" + text
        else:
            messages.append({"role": role, "content": text})

    for r in rows:
        role = r["role"]
        if role == "user":
            text = r["content"] or ""
        elif role == "assistant":
            p = extract_json_object(r["content"] or "")
            text = None
            if isinstance(p, dict) and p.get("reply"):
                text = str(p["reply"])
            if not text:
                text = (r["content"] or "")[:400]
        else:
            continue
        _push(role, text)
    block = "\n\n当前版本（v%d）\npositive: %s\nnegative: %s" % (
        int(version_row["version_no"]),
        version_row["positive"] or "",
        version_row["negative"] or "",
    )
    _push("user", new_content + block)
    return messages


def _insert_user_message(conn: sqlite3.Connection, thread_id: int, content: str, version_id: int, ts: str) -> int:
    cur = conn.execute(
        "INSERT INTO chat_messages(thread_id, role, content, base_version_id, cost_cny, created_at) VALUES (?,?,?,?,?,?)",
        (int(thread_id), "user", content, int(version_id), 0.0, ts),
    )
    return int(cur.lastrowid)


def post_message(
    settings: Settings,
    conn: sqlite3.Connection,
    thread_id: int,
    content: str,
    base_version_id: int | None = None,
    adapter=None,
    model_key: str | None = None,
) -> dict[str, Any]:
    thread = conn.execute("SELECT * FROM chat_threads WHERE id=?", (int(thread_id),)).fetchone()
    if not thread:
        raise not_found("对话线程不存在", "thread_not_found")
    prompt = conn.execute("SELECT * FROM prompts WHERE id=?", (int(thread["prompt_id"]),)).fetchone()
    if not prompt:
        raise not_found("提示词不存在", "prompt_not_found")
    if not isinstance(content, str) or not content.strip():
        raise unprocessable("validation_error", "消息内容不能为空")
    content = content.strip()
    if len(content) > 4000:
        raise unprocessable("validation_error", "消息内容最长 4000 字")
    if base_version_id is not None:
        vrow = conn.execute(
            "SELECT * FROM prompt_versions WHERE id=? AND prompt_id=?",
            (int(base_version_id), int(prompt["id"])),
        ).fetchone()
        if not vrow:
            raise bad_request("base_version_id 不属于该提示词", "version_parent_mismatch")
    else:
        if prompt["head_version_id"] is None:
            raise unprocessable("validation_error", "该提示词还没有版本")
        vrow = conn.execute(
            "SELECT * FROM prompt_versions WHERE id=?", (int(prompt["head_version_id"]),)
        ).fetchone()

    chat_model = models_svc.resolve_capability_model(
        conn,
        "chat_rewrite",
        explicit_key=model_key,
        secrets=settings.secrets,
        require_secret=True,
    )
    quota_svc.check_quota_before_spend(conn, None)

    backend = chat_model.get("backend_config") or {}
    context_turns = int(backend.get("context_turns") or settings.config.get("context_turns", 10) or 10)
    prior_rows = _message_rows(conn, thread_id)
    messages = _build_context_messages(prior_rows, content, vrow, context_turns)
    system = build_system_prompt(settings, conn, chat_model)
    if adapter is None:
        adapter = make_rewrite_adapter(settings, chat_model, settings.secrets)
    max_tokens = int(backend.get("max_tokens", 1200))

    normalized: dict[str, Any] | None = None
    raw_text = ""
    attempts = 0
    total_cost = 0.0
    total_tin = 0
    total_tout = 0
    has_usage = False
    last_provider: str | None = None
    last_model: str | None = None

    for attempt in range(2):
        attempts += 1
        msgs = copy.deepcopy(messages)
        if attempt == 1 and msgs:
            msgs[-1]["content"] += RETRY_HINT
        try:
            result = adapter.generate(system=system, messages=msgs, max_tokens=max_tokens)
        except LLMError as e:
            msg = redact(e.message, settings.secrets.all_values())
            # 仅当先前已有成功调用（如第 1 次返回非法 JSON 产生了费用/usage）时才落一条错误记录保留费用；
            # 首次就不可达/超时（无任何费用）不落 user/assistant，避免重发时上下文重复。
            if total_cost > 0 or has_usage:
                err_ts = now_iso()
                with tx(conn):
                    _insert_user_message(conn, thread_id, content, int(vrow["id"]), err_ts)
                    conn.execute(
                        """INSERT INTO chat_messages
                           (thread_id, role, content, base_version_id, llm_provider, llm_model,
                            tokens_in, tokens_out, cost_cny, error, created_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            int(thread_id),
                            "assistant",
                            raw_text[:8000],
                            int(vrow["id"]),
                            last_provider,
                            last_model,
                            total_tin if has_usage else None,
                            total_tout if has_usage else None,
                            round(total_cost, 6),
                            "llm_error",
                            err_ts,
                        ),
                    )
                    conn.execute("UPDATE chat_threads SET updated_at=? WHERE id=?", (err_ts, int(thread_id)))
            if e.kind == "timeout":
                raise ApiError(504, "llm_timeout", msg)
            if e.kind == "not_configured" and total_cost <= 0 and not has_usage:
                raise ApiError(409, "model_secret_missing", msg, {"model_key": chat_model["key"]})
            raise ApiError(502, "llm_unavailable", msg)
        last_provider = result.provider
        last_model = result.model
        if result.tokens_in is not None:
            total_tin += int(result.tokens_in)
            has_usage = True
        if result.tokens_out is not None:
            total_tout += int(result.tokens_out)
            has_usage = True
        total_cost += float(result.cost_cny or 0.0)
        raw_text = result.text or ""
        parsed = extract_json_object(raw_text)
        normalized = _normalize_rewrite(parsed) if parsed is not None else None
        if normalized is not None:
            break

    cost_final = round(total_cost, 6)
    tin_val = total_tin if has_usage else None
    tout_val = total_tout if has_usage else None

    if normalized is None:
        err_ts = now_iso()
        with tx(conn):
            _insert_user_message(conn, thread_id, content, int(vrow["id"]), err_ts)
            cur = conn.execute(
                """INSERT INTO chat_messages
                   (thread_id, role, content, base_version_id, suggested_positive, suggested_negative, suggested_note,
                    llm_provider, llm_model, tokens_in, tokens_out, cost_cny, error, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(thread_id),
                    "assistant",
                    raw_text[:8000],
                    int(vrow["id"]),
                    None,
                    None,
                    None,
                    last_provider,
                    last_model,
                    tin_val,
                    tout_val,
                    cost_final,
                    "invalid_json",
                    err_ts,
                ),
            )
            aid = int(cur.lastrowid)
            conn.execute("UPDATE chat_threads SET updated_at=? WHERE id=?", (err_ts, int(thread_id)))
        raise ApiError(
            502,
            "llm_invalid_output",
            "模型未按要求返回合法 JSON，可重试",
            {"assistant_message_id": aid, "attempts": attempts},
        )

    pos = normalized["positive"]
    neg = normalized["negative"]
    note = normalized["note"]
    a_ts = now_iso()
    with tx(conn):
        user_mid = _insert_user_message(conn, thread_id, content, int(vrow["id"]), a_ts)
        cur = conn.execute(
            """INSERT INTO chat_messages
               (thread_id, role, content, base_version_id, suggested_positive, suggested_negative, suggested_note,
                llm_provider, llm_model, tokens_in, tokens_out, cost_cny, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                int(thread_id),
                "assistant",
                json.dumps(
                    {
                        "reply": normalized["reply"],
                        "positive": pos,
                        "negative": neg,
                        "note": note,
                    },
                    ensure_ascii=False,
                ),
                int(vrow["id"]),
                pos,
                neg,
                note,
                last_provider,
                last_model,
                tin_val,
                tout_val,
                cost_final,
                a_ts,
            ),
        )
        aid = int(cur.lastrowid)
        conn.execute("UPDATE chat_threads SET updated_at=? WHERE id=?", (a_ts, int(thread_id)))
        audit_event(
            conn,
            "chat_message",
            aid,
            "chat.message",
            {
                "thread_id": int(thread_id),
                "message_id": aid,
                "version_id": int(vrow["id"]),
                "model_key": chat_model["key"],
            },
        )

    row = conn.execute(
        """SELECT m.*, v.version_no AS base_version_no, av.version_no AS adopted_version_no
           FROM chat_messages m
           LEFT JOIN prompt_versions v ON v.id = m.base_version_id
           LEFT JOIN prompt_versions av ON av.id = m.adopted_version_id
           WHERE m.id=?""",
        (aid,),
    ).fetchone()
    assistant = message_row_to_dict(row)
    diff_res = diff_fields(
        {"positive": vrow["positive"] or "", "negative": vrow["negative"] or ""},
        {
            "positive": pos if pos is not None else (vrow["positive"] or ""),
            "negative": neg if neg is not None else (vrow["negative"] or ""),
        },
    )
    assistant["diff_vs_base"] = {
        "base_version_id": int(vrow["id"]),
        "base_version_no": int(vrow["version_no"]),
        "fields": diff_res["fields"],
        "identical": diff_res["identical"],
    }
    assistant["suggested"] = {
        "positive": pos,
        "negative": neg,
        "note": note,
    }
    assistant["reply"] = normalized["reply"]
    urow = conn.execute(
        """SELECT m.*, v.version_no AS base_version_no, av.version_no AS adopted_version_no
           FROM chat_messages m
           LEFT JOIN prompt_versions v ON v.id = m.base_version_id
           LEFT JOIN prompt_versions av ON av.id = m.adopted_version_id
           WHERE m.id=?""",
        (user_mid,),
    ).fetchone()
    return {"user_message": message_row_to_dict(urow), "assistant_message": assistant}


def adopt_message(
    conn: sqlite3.Connection,
    message_id: int,
    *,
    positive: str | None = None,
    negative: str | None = None,
    note: str | None = None,
    set_head: bool = True,
) -> dict[str, Any]:
    m = conn.execute("SELECT * FROM chat_messages WHERE id=?", (int(message_id),)).fetchone()
    if not m:
        raise not_found("消息不存在", "message_not_found")
    if m["role"] != "assistant":
        raise bad_request("只能采纳 assistant 消息", "not_adoptable")
    if m["adopted_version_id"] is not None:
        raise conflict(
            "already_adopted",
            "该消息已采纳为新版本",
            {"message_id": int(message_id), "adopted_version_id": int(m["adopted_version_id"])},
        )
    if m["suggested_positive"] is None:
        raise bad_request("该消息没有可采纳的候选（可能是反问/解析失败）", "not_adoptable")
    thread = conn.execute("SELECT * FROM chat_threads WHERE id=?", (int(m["thread_id"]),)).fetchone()
    if not thread:
        raise not_found("对话线程不存在", "thread_not_found")
    prompt_id = int(thread["prompt_id"])
    prompt = versions_svc.get_prompt_row(conn, prompt_id)

    pos = positive if positive is not None else m["suggested_positive"]
    if negative is not None:
        neg = negative
    elif m["suggested_negative"] is not None:
        neg = m["suggested_negative"]
    else:
        neg = ""
    if note is not None:
        note_final = note
    elif m["suggested_note"]:
        note_final = m["suggested_note"]
    else:
        reply = ""
        parsed = extract_json_object(m["content"] or "")
        if isinstance(parsed, dict) and parsed.get("reply"):
            reply = str(parsed["reply"])
        note_final = ("对话改写：%s" % reply)[:60] if reply else "对话改写"
    parent = m["base_version_id"] if m["base_version_id"] is not None else prompt["head_version_id"]
    # P2-8: 在同一事务内重新检查已采纳标志 → 建版本 → 条件更新 adopted_version_id（并发 adopt 只有一个成功，无孤儿版本）
    with tx(conn):
        m2 = conn.execute("SELECT adopted_version_id FROM chat_messages WHERE id=?", (int(message_id),)).fetchone()
        if m2 is not None and m2["adopted_version_id"] is not None:
            raise conflict(
                "already_adopted",
                "该消息已采纳为新版本",
                {"message_id": int(message_id), "adopted_version_id": int(m2["adopted_version_id"])},
            )
        version = versions_svc.create_version(
            conn,
            prompt_id,
            positive=pos,
            negative=neg,
            note=note_final,
            parent_version_id=parent,
            source="chat_rewrite",
            source_ref_id=str(message_id),
            set_head=bool(set_head),
            validate_parent=True,
            in_tx=True,
        )
        cur = conn.execute(
            "UPDATE chat_messages SET adopted_version_id=? WHERE id=? AND adopted_version_id IS NULL",
            (version["id"], int(message_id)),
        )
        if cur.rowcount == 0:
            raise conflict(
                "already_adopted",
                "该消息已采纳为新版本",
                {"message_id": int(message_id)},
            )
        audit_event(
            conn,
            "version",
            version["id"],
            "version.adopt",
            {
                "message_id": int(message_id),
                "version_id": version["id"],
                "version_no": version["version_no"],
                "prompt_id": prompt_id,
            },
        )
    return {
        "version": version,
        "version_id": version["id"],
        "prompt_id": prompt_id,
        "message_id": int(message_id),
        "adopted_version_id": version["id"],
    }
