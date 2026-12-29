"""反推提示词（R5）：VLM 调用、三档风格、JSON 容错、adopt 到新提示词/既有提示词新版本。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..api.errors import ApiError, bad_request, conflict, not_found, unprocessable
from ..config import Settings
from ..db import connect, tx
from ..llm.base import LLMError
from ..llm.openai_compat import make_caption_adapter
from ..util import now_iso, redact, truncate
from . import images as images_svc
from . import models as models_svc
from . import prompts as prompts_svc
from . import quota as quota_svc
from . import versions as versions_svc
from .audit import audit_event
from .llm_json import extract_json_object

STYLES = ("zh_natural", "en_natural", "en_tags")

STYLE_PROMPTS = {
    "zh_natural": (
        "输出风格：中文自然语言（适配 Qwen-Image / Seedream）。positive 为 60–150 字中文自然语言描述，"
        "negative 可留空，tags 留空数组。"
    ),
    "en_natural": (
        "Output style: English natural-language paragraph (Flux / Seedream). "
        "positive is an English paragraph; negative may be empty; note is one Chinese sentence; tags is an empty array."
    ),
    "en_tags": (
        "Output style: English comma-separated tags (SDXL/LoRA). positive must contain ≤40 English tags ordered by "
        "importance (quality/medium tags only when clearly visible in the image); negative may be a common negative "
        "template; tags lists the tags."
    ),
}

BASE_SYSTEM_PROMPT = """你是图像提示词反推助手。根据用户提供的图片，描述图中「可见」的事实，用于给文生图模型写提示词。
规则：
1. 只描述图中可见事实；不推测人物身份，不报出受版权保护的角色/作品/品牌名称。
2. 严格按顺序组织：主体 → 外观/服饰/动作 → 场景 → 构图/镜头 → 光线/色调 → 风格/媒介。
3. 不要输出额外解释，只输出一个 JSON 对象，不要 Markdown 代码块：
{"description":"客观描述","positive":"提示词正文","negative":"负向提示词或空字符串","tags":["标签…"]}
4. positive 不能为空，长度不超过 2000 字符。
{style_prompt}"""

JSON_RETRY_HINT = "\n\n上次输出不是合法 JSON。请只输出一个 JSON 对象，不要 Markdown 代码块或额外文字。"


def build_system_prompt(style: str) -> str:
    return BASE_SYSTEM_PROMPT.replace("{style_prompt}", STYLE_PROMPTS.get(style, ""))


def build_user_text(style: str, extra_instruction: str) -> str:
    extra = (extra_instruction or "").strip() or "无"
    return "请按所选风格反推这张图片的提示词。\n风格：%s\n补充指令：%s" % (style, extra)


def _parse_vlm_output(text: str) -> tuple[dict[str, Any] | None, str | None]:
    """返回 (parsed, error_code)。"""
    if not isinstance(text, str) or not text.strip():
        return None, "E_EMPTY_OUTPUT"
    parsed = extract_json_object(text)
    if parsed is None:
        return None, "E_INVALID_OUTPUT"
    pos = parsed.get("positive")
    if not isinstance(pos, str) or not pos.strip():
        return None, "E_EMPTY_OUTPUT"
    if len(pos) > 2000:
        return None, "E_INVALID_OUTPUT"
    desc = parsed.get("description")
    neg = parsed.get("negative")
    tags = parsed.get("tags")
    if desc is not None and not isinstance(desc, str):
        desc = str(desc)
    if neg is not None and not isinstance(neg, str):
        neg = str(neg)
    if isinstance(tags, list):
        tags_list = [str(t).strip() for t in tags if str(t).strip()]
    elif isinstance(tags, str):
        tags_list = [t.strip() for t in tags.split(",") if t.strip()]
    else:
        tags_list = []
    return {
        "description": desc or "",
        "positive": pos.strip(),
        "negative": neg or "",
        "tags": tags_list[:80],
    }, None


def run_row_to_dict(row: sqlite3.Row | dict) -> dict[str, Any]:
    d = dict(row)
    try:
        tags = json.loads(d.get("parsed_tags_json") or "[]")
        if not isinstance(tags, list):
            tags = []
    except Exception:
        tags = []
    return {
        "id": int(d["id"]),
        "run_id": int(d["id"]),
        "upload_id": int(d["upload_id"]),
        "upload_url": "/api/uploads/%d/file" % int(d["upload_id"]),
        "style": d["style"],
        "extra_instruction": d.get("extra_instruction") or "",
        "vlm_key": d["vlm_key"],
        "vlm_model": d.get("vlm_model"),
        "status": d["status"],
        "raw_output": d.get("raw_output"),
        "description": d.get("description"),
        "parsed_positive": d.get("parsed_positive"),
        "parsed_negative": d.get("parsed_negative"),
        "parsed_tags": tags,
        "error": d.get("error"),
        "cost_cny": float(d.get("cost_cny") or 0),
        "created_prompt_id": d.get("created_prompt_id"),
        "created_version_id": d.get("created_version_id"),
        "adopted": d.get("created_version_id") is not None,
        "created_at": d["created_at"],
        "finished_at": d.get("finished_at"),
    }


def create_run(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    upload_id: int,
    style: str,
    extra_instruction: str = "",
    vlm_key: str | None = None,
    model_key: str | None = None,
) -> dict[str, Any]:
    images_svc.get_upload(conn, upload_id)
    if style not in STYLES:
        raise unprocessable("validation_error", "style 非法", {"allowed": list(STYLES)})
    if extra_instruction is None:
        extra_instruction = ""
    if not isinstance(extra_instruction, str):
        raise unprocessable("validation_error", "extra_instruction 必须是字符串")
    if len(extra_instruction) > 1000:
        raise unprocessable("validation_error", "extra_instruction 最长 1000 字")
    caption_model = models_svc.resolve_capability_model(
        conn,
        "img2prompt",
        explicit_key=(model_key or vlm_key),
        secrets=settings.secrets,
        require_secret=True,
    )
    quota_svc.check_quota_before_spend(conn, None)
    backend = caption_model.get("backend_config") or {}
    key_name = str(caption_model["key"])
    model_name = str(caption_model.get("model_name") or backend.get("model") or key_name)
    ts = now_iso()
    with tx(conn):
        cur = conn.execute(
            """INSERT INTO img2prompt_runs(upload_id, style, extra_instruction, vlm_key, vlm_model, status, cost_cny, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (int(upload_id), style, extra_instruction.strip(), key_name, model_name, "queued", 0.0, ts),
        )
        run_id = int(cur.lastrowid)
        audit_event(
            conn,
            "img2prompt_run",
            run_id,
            "img2prompt.create",
            {"run_id": run_id, "upload_id": int(upload_id), "model_key": key_name},
        )
    row = conn.execute("SELECT * FROM img2prompt_runs WHERE id=?", (run_id,)).fetchone()
    return run_row_to_dict(row)


def process_run(settings: Settings, run_id: int) -> None:
    """后台处理一次反推：queued → running → succeeded/failed。

    任何未预期异常（读图 OSError、落盘等）都会被兜底置 failed，避免 run 永久停在 running。
    """
    conn = connect(settings)
    try:
        _process_run_inner(settings, conn, run_id)
    except Exception as exc:  # noqa: BLE001
        try:
            _fail_run(settings, conn, run_id, "E_INTERNAL: %s" % type(exc).__name__, None, 0.0)
        except Exception:  # noqa: BLE001
            pass
    finally:
        conn.close()


def _process_run_inner(settings: Settings, conn: sqlite3.Connection, run_id: int) -> None:
    row = conn.execute("SELECT * FROM img2prompt_runs WHERE id=?", (int(run_id),)).fetchone()
    if not row or row["status"] != "queued":
        return
    with tx(conn):
        conn.execute("UPDATE img2prompt_runs SET status='running' WHERE id=? AND status='queued'", (int(run_id),))
    upload = images_svc.get_upload(conn, int(row["upload_id"]))
    try:
        upload_path = images_svc.resolve_upload_path(settings, upload)
        image_bytes = upload_path.read_bytes()
    except (ApiError, OSError) as e:
        msg = e.message if isinstance(e, ApiError) else ("读取上传文件失败: %s" % type(e).__name__)
        _fail_run(settings, conn, run_id, "E_UPLOAD_MISSING: " + msg, None, 0.0)
        return
    mime = str(upload["mime"])
    style = row["style"]
    system = build_system_prompt(style)
    user_text = build_user_text(style, row["extra_instruction"] or "")
    model_key = str(row["vlm_key"] or "")
    mrow = conn.execute("SELECT * FROM model_configs WHERE key=?", (model_key,)).fetchone() if model_key else None
    if not mrow:
        _fail_run(
            settings,
            conn,
            run_id,
            "E_MODEL_UNAVAILABLE: 反推模型 %s 已不存在，请到 系统配置 → 能力指派 重新选择模型" % model_key,
            None,
            0.0,
        )
        return
    caption_model = models_svc.parse_model_row_raw(mrow)
    if not caption_model["enabled"] or not models_svc.has_capability(caption_model, "img2prompt"):
        _fail_run(
            settings,
            conn,
            run_id,
            "E_MODEL_UNAVAILABLE: 反推模型『%s』不可用（已停用或不再支持反推提示词）" % models_svc.model_display(caption_model),
            None,
            0.0,
        )
        return
    backend = caption_model.get("backend_config") or {}
    adapter = make_caption_adapter(settings, caption_model, settings.secrets)
    max_tokens = int(backend.get("max_tokens", 600))
    timeout_s = float(backend.get("timeout_s", 45))
    total_cost = 0.0
    last_raw = ""
    parsed: dict[str, Any] | None = None
    last_err_code = "E_INVALID_OUTPUT"
    last_err_msg = "反推失败"
    model_used = row["vlm_model"]
    for attempt in range(2):
        # P2-10: 仅上次是「非法 JSON」时才附带 JSON 重试提示；超时/空输出不误导模型
        suffix = JSON_RETRY_HINT if (attempt == 1 and last_err_code == "E_INVALID_OUTPUT") else ""
        text = user_text + suffix
        try:
            result = adapter.caption(
                image_bytes=image_bytes,
                mime=mime,
                system=system,
                user_text=text,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
            )
        except LLMError as e:
            total_cost = round(total_cost, 6)
            if e.kind == "not_configured":
                _fail_run(settings, conn, run_id, e.message, last_raw or None, total_cost)
                return
            if e.kind == "timeout" and attempt == 0:
                last_err_code = "E_TIMEOUT"
                last_err_msg = e.message
                continue
            last_err_code = "E_TIMEOUT" if e.kind == "timeout" else "E_UPSTREAM"
            last_err_msg = redact(e.message, settings.secrets.all_values())
            break
        total_cost += float(result.cost_cny or 0)
        model_used = result.model or model_used
        last_raw = result.text or ""
        parsed, err_code = _parse_vlm_output(last_raw)
        if parsed is not None:
            break
        last_err_code = err_code or "E_INVALID_OUTPUT"
        last_err_msg = (
            "模型返回空输出"
            if last_err_code == "E_EMPTY_OUTPUT"
            else ("模型未按要求返回合法 JSON 或 positive 为空" if last_err_code == "E_INVALID_OUTPUT" else last_err_msg)
        )
        if attempt == 0:
            continue
    if parsed is None:
        _fail_run(
            settings,
            conn,
            run_id,
            "%s: %s" % (last_err_code, truncate(redact(last_err_msg, settings.secrets.all_values()), 300)),
            last_raw or None,
            round(total_cost, 6),
            model_used=model_used,
        )
        return
    ts = now_iso()
    with tx(conn):
        cur = conn.execute(
            """UPDATE img2prompt_runs SET status='succeeded', raw_output=?, description=?, parsed_positive=?,
               parsed_negative=?, parsed_tags_json=?, error=NULL, cost_cny=?, vlm_model=?, finished_at=?
               WHERE id=? AND status='running'""",
            (
                (last_raw or "")[:8000],
                parsed["description"],
                parsed["positive"],
                parsed["negative"],
                json.dumps(parsed["tags"], ensure_ascii=False),
                round(total_cost, 6),
                model_used,
                ts,
                int(run_id),
            ),
        )
        if cur.rowcount:
            audit_event(
                conn,
                "img2prompt_run",
                run_id,
                "img2prompt.succeeded",
                {"run_id": int(run_id), "upload_id": int(row["upload_id"]), "cost_cny": round(total_cost, 6)},
            )


def _fail_run(
    settings: Settings,
    conn: sqlite3.Connection,
    run_id: int,
    error: str,
    raw_output: str | None,
    cost_cny: float,
    model_used: str | None = None,
) -> None:
    ts = now_iso()
    err = truncate(redact(error, settings.secrets.all_values()), 500)
    with tx(conn):
        if model_used:
            cur = conn.execute(
                "UPDATE img2prompt_runs SET status='failed', error=?, raw_output=?, cost_cny=?, vlm_model=?, finished_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (err, (raw_output or "")[:8000] if raw_output is not None else None, cost_cny, model_used, ts, int(run_id)),
            )
        else:
            cur = conn.execute(
                "UPDATE img2prompt_runs SET status='failed', error=?, raw_output=?, cost_cny=?, finished_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (err, (raw_output or "")[:8000] if raw_output is not None else None, cost_cny, ts, int(run_id)),
            )
        if cur.rowcount:
            audit_event(
                conn,
                "img2prompt_run",
                run_id,
                "img2prompt.failed",
                {"run_id": int(run_id), "cost_cny": cost_cny},
            )


def recover_running_runs(conn: sqlite3.Connection) -> int:
    """启动恢复：进程重启前遗留的 queued/running 反推运行置 failed（E_RESTART），不自动重发网络请求。"""
    ts = now_iso()
    rows = conn.execute("SELECT id FROM img2prompt_runs WHERE status IN ('queued','running')").fetchall()
    if not rows:
        return 0
    with tx(conn):
        for r in rows:
            cur = conn.execute(
                "UPDATE img2prompt_runs SET status='failed', error=?, finished_at=? WHERE id=? AND status IN ('queued','running')",
                ("E_RESTART: 进程重启前未完成，请重新反推", ts, int(r["id"])),
            )
            if cur.rowcount:
                audit_event(
                    conn,
                    "img2prompt_run",
                    r["id"],
                    "img2prompt.restart_recovered",
                    {"run_id": int(r["id"]), "status": "failed"},
                )
    return len(rows)


def get_run(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM img2prompt_runs WHERE id=?", (int(run_id),)).fetchone()
    if not row:
        raise not_found("反推运行不存在", "run_not_found")
    out = run_row_to_dict(row)
    if out["created_prompt_id"]:
        p = conn.execute("SELECT title FROM prompts WHERE id=?", (out["created_prompt_id"],)).fetchone()
        out["created_prompt_title"] = p["title"] if p else None
    if out["created_version_id"]:
        v = conn.execute("SELECT version_no FROM prompt_versions WHERE id=?", (out["created_version_id"],)).fetchone()
        out["created_version_no"] = v["version_no"] if v else None
    return out


def history(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 20), 100))
    rows = conn.execute(
        "SELECT * FROM img2prompt_runs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    out = []
    for r in rows:
        d = run_row_to_dict(r)
        d["positive_preview"] = (d.get("parsed_positive") or "")[:80]
        out.append(d)
    return out


def adopt_run(conn: sqlite3.Connection, run_id: int, body: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM img2prompt_runs WHERE id=?", (int(run_id),)).fetchone()
    if not row:
        raise not_found("反推运行不存在", "run_not_found")
    if row["status"] != "succeeded":
        raise conflict(
            "run_not_succeeded",
            "只能采纳已成功的反推运行（当前：%s）" % row["status"],
            {"status": row["status"], "error": row["error"]},
        )
    if row["created_version_id"] is not None:
        raise conflict(
            "already_adopted",
            "该反推运行已采纳",
            {
                "run_id": int(run_id),
                "created_prompt_id": row["created_prompt_id"],
                "created_version_id": row["created_version_id"],
            },
        )
    target = body.get("target")
    if target not in ("new", "existing"):
        raise unprocessable("validation_error", "target 只能是 new 或 existing")

    def _str_or(default: Any, key: str) -> str:
        v = body.get(key)
        if v is None:
            v = default
        if v is None:
            return ""
        if not isinstance(v, str):
            raise unprocessable("validation_error", "%s 必须是字符串" % key)
        return v

    positive = _str_or(row["parsed_positive"], "positive").strip()
    if not positive:
        raise unprocessable("validation_error", "positive 不能为空")
    negative = _str_or(row["parsed_negative"] or "", "negative")
    note = _str_or("", "note")
    set_head = bool(body.get("set_head", True))

    def _claim_again() -> None:
        r2 = conn.execute("SELECT created_version_id FROM img2prompt_runs WHERE id=?", (int(run_id),)).fetchone()
        if r2 is not None and r2["created_version_id"] is not None:
            raise conflict(
                "already_adopted",
                "该反推运行已采纳",
                {"run_id": int(run_id), "created_version_id": r2["created_version_id"]},
            )

    if target == "new":
        title = body.get("title")
        if title is None or (isinstance(title, str) and not title.strip()):
            title = "反推提示词 %s" % now_iso()[:16]
        tags = body.get("tags")
        # P2-8: 同一事务内重新检查已采纳标记并建提示词 v1 + 回写 run，保证原子/幂等
        with tx(conn):
            _claim_again()
            created = prompts_svc.create_prompt(
                conn,
                title=title,
                tags=tags if tags is not None else [],
                description=row["description"] or "",
                positive=positive,
                negative=negative,
                note=note,
                source="img2prompt",
                source_ref_id=str(run_id),
                in_tx=True,
            )
            prompt_id = int(created["prompt"]["id"])
            version = created["head_version"]
            conn.execute(
                "UPDATE img2prompt_runs SET created_prompt_id=?, created_version_id=? WHERE id=?",
                (prompt_id, int(version["id"]), int(run_id)),
            )
            audit_event(
                conn,
                "img2prompt_run",
                run_id,
                "img2prompt.adopt",
                {"run_id": int(run_id), "prompt_id": prompt_id, "version_id": int(version["id"]), "version_no": 1},
            )
        return {
            "prompt_id": prompt_id,
            "version_id": int(version["id"]),
            "version": version,
            "prompt": created["prompt"],
        }

    # target == "existing"
    prompt_id = body.get("prompt_id")
    if prompt_id is None:
        raise unprocessable("validation_error", "target=existing 时 prompt_id 必填")
    try:
        prompt_id = int(prompt_id)
    except Exception:
        raise unprocessable("validation_error", "prompt_id 必须是整数")
    parent = body.get("parent_version_id")
    if parent is not None:
        try:
            parent = int(parent)
        except Exception:
            raise unprocessable("validation_error", "parent_version_id 必须是整数")
    with tx(conn):
        _claim_again()
        prompt = versions_svc.get_prompt_row(conn, prompt_id)
        parent_id = parent if parent is not None else prompt["head_version_id"]
        version = versions_svc.create_version(
            conn,
            prompt_id,
            positive=positive,
            negative=negative,
            note=note,
            parent_version_id=parent_id,
            source="img2prompt",
            source_ref_id=str(run_id),
            set_head=set_head,
            validate_parent=True,
            in_tx=True,
        )
        conn.execute(
            "UPDATE img2prompt_runs SET created_prompt_id=?, created_version_id=? WHERE id=?",
            (prompt_id, int(version["id"]), int(run_id)),
        )
        audit_event(
            conn,
            "img2prompt_run",
            run_id,
            "img2prompt.adopt",
            {
                "run_id": int(run_id),
                "prompt_id": prompt_id,
                "version_id": int(version["id"]),
                "version_no": int(version["version_no"]),
            },
        )
    return {"prompt_id": prompt_id, "version_id": int(version["id"]), "version": version}
