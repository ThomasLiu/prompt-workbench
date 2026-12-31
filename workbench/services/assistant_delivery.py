"""对话助手投递（item 472 §6）：AssistantDelivery 抽象 + OrcaDelivery / CommandDelivery / MockDelivery。

- 投递只是「通知助手来读并回帖」，不等于助手已回复；助手回复由 bot 调
  POST /api/wb/folders/{fid}/messages（C2）落库。
- 日志只记 status/exit_code/耗时，不记消息正文。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from ..config import Settings
from ..db import connect, tx
from ..util import now_iso, redact, write_file_0600

ERROR_CODES = (
    "assistant_not_found",
    "assistant_unreachable",
    "assistant_timeout",
    "assistant_cli_missing",
)

NOT_APPLICABLE_MESSAGE = "尚未设置对话助手：请到「本机设置 → 对话助手」设定一个 Orca bot 名称"


@dataclass
class DeliveryResult:
    status: str  # delivered | failed
    error_code: str | None = None
    error_message: str | None = None


def build_subject(folder: dict[str, Any]) -> str:
    project_name = str(folder.get("project_name") or "工作台")
    return "%s / %s · 新消息" % (project_name, folder.get("name") or "")


def build_body_text(*, assistant_name: str, folder: dict[str, Any], message: dict[str, Any], origin: str) -> str:
    fid = int(folder.get("id") or 0)
    rrid = message.get("review_request_id")
    rrid_text = str(int(rrid)) if rrid is not None else "<rrid>"
    lines = [
        "[提示词工作台] 文件夹「%s」（项目「%s」）有新消息。" % (folder.get("name") or "", folder.get("project_name") or ""),
        "读对话：GET %s/api/wb/folders/%d/messages" % (origin, fid),
        "回帖（必须带 X-WB-Bot: %s 与 X-WB-Request: 1）：" % assistant_name,
        "  POST %s/api/wb/folders/%d/messages" % (origin, fid),
        '  body: {"body":"...", "client_token":"...", "draft":{"positive":"...","negative":"","note":"","cited_annotation_ids":[...]}, "annotation_replies":[...]}',
        "若消息为评审请求：GET %s/api/wb/review-requests/%s 读取结构化批注与快照，并逐条回应。" % (origin, rrid_text),
        "--- 主人消息 ---",
        str(message.get("body") or ""),
    ]
    return "\n".join(lines) + "\n"


def _timeout_s(settings: Settings) -> float:
    env = os.environ.get("WB_ASSISTANT_TIMEOUT_S")
    raw = env if env not in (None, "") else settings.config.get("assistant_delivery_timeout_s", 15.0)
    try:
        val = float(raw)
    except Exception:
        val = 15.0
    return val if val > 0 else 15.0


def _sec_text(seconds: float) -> str:
    return "%g" % seconds


def classify_failure_output(output: str, assistant_name: str) -> tuple[str, str]:
    """按退出输出判断是 assistant_not_found 还是 assistant_unreachable。"""
    low = (output or "").lower()
    missing = bool(re.search(r"not\s*found|不存在|unknown|no\s+such|找不到|未找到", low, re.IGNORECASE))
    mentions = "bot" in low or assistant_name.lower() in low or "助手" in low
    if missing and mentions:
        return "assistant_not_found", "对话助手「%s」不存在：请到「本机设置」检查助手名称" % assistant_name
    return "assistant_unreachable", ""


class AssistantDelivery(ABC):
    @abstractmethod
    def deliver(
        self,
        *,
        assistant_name: str,
        folder: dict[str, Any],
        message: dict[str, Any],
        settings: Settings,
        origin: str = "",
    ) -> DeliveryResult: ...


class OrcaDelivery(AssistantDelivery):
    """默认实现：本机 Orca CLI（argv 列表，shell=False）。"""

    def deliver(self, *, assistant_name, folder, message, settings, origin="") -> DeliveryResult:
        started = time.monotonic()
        cli = str(settings.config.get("orca_cli_path") or "orca")
        subject = build_subject(folder)
        body_text = build_body_text(
            assistant_name=assistant_name, folder=folder, message=message, origin=origin or "http://127.0.0.1:8765"
        )
        tmp = settings.tmp_dir / ("assistant-msg-%s.txt" % uuid.uuid4().hex)
        timeout = _timeout_s(settings)
        exit_code: Any = None
        try:
            settings.tmp_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(str(settings.tmp_dir), 0o700)
            except OSError:
                pass
            write_file_0600(tmp, body_text.encode("utf-8"))
            argv = [
                cli,
                "orchestration",
                "send",
                "--to",
                "bot:%s" % assistant_name,
                "--type",
                "question",
                "--subject",
                subject,
                "--body-file",
                str(tmp),
            ]
            try:
                proc = subprocess.run(
                    argv, capture_output=True, text=True, timeout=timeout, check=False, shell=False
                )
                exit_code = proc.returncode
                output = (proc.stderr or "") + ("\n" + proc.stdout if proc.stdout else "")
            except subprocess.TimeoutExpired:
                result = DeliveryResult(
                    status="failed",
                    error_code="assistant_timeout",
                    error_message="对话助手未在 %s 秒内响应；可稍后重试" % _sec_text(timeout),
                )
                _log(settings, "orca", result.status, "timeout", started)
                return result
            except FileNotFoundError:
                result = DeliveryResult(
                    status="failed",
                    error_code="assistant_cli_missing",
                    error_message="找不到 orca 命令：请确认本机已安装 Orca CLI，或在 config.json 配置 orca_cli_path",
                )
                _log(settings, "orca", result.status, "missing", started)
                return result
            except OSError as e:
                result = DeliveryResult(
                    status="failed",
                    error_code="assistant_cli_missing",
                    error_message="无法执行 orca 命令：%s" % type(e).__name__,
                )
                _log(settings, "orca", result.status, "oserror", started)
                return result
            if proc.returncode == 0:
                result = DeliveryResult(status="delivered")
                _log(settings, "orca", result.status, 0, started)
                return result
            code, msg = classify_failure_output(output, assistant_name)
            if not msg:
                excerpt = redact(output.strip(), settings.secrets.all_values(), 200)
                msg = "投递失败（退出码 %d）：%s" % (proc.returncode, excerpt)
            result = DeliveryResult(status="failed", error_code=code, error_message=msg)
            _log(settings, "orca", result.status, exit_code, started)
            return result
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass


class CommandDelivery(AssistantDelivery):
    """argv 模板投递（测试/演示用；占位符 {assistant} {subject} {body_file} {folder_id} {message_id}）。"""

    def deliver(self, *, assistant_name, folder, message, settings, origin="") -> DeliveryResult:
        started = time.monotonic()
        template = settings.config.get("assistant_delivery_command") or []
        if not isinstance(template, list) or not template:
            result = DeliveryResult(
                status="failed",
                error_code="assistant_unreachable",
                error_message="未配置 assistant_delivery_command",
            )
            _log(settings, "command", result.status, None, started)
            return result
        subject = build_subject(folder)
        body_text = build_body_text(
            assistant_name=assistant_name, folder=folder, message=message, origin=origin or "http://127.0.0.1:8765"
        )
        tmp = settings.tmp_dir / ("assistant-msg-%s.txt" % uuid.uuid4().hex)
        timeout = _timeout_s(settings)
        try:
            settings.tmp_dir.mkdir(parents=True, exist_ok=True)
            write_file_0600(tmp, body_text.encode("utf-8"))
            mapping = {
                "{assistant}": assistant_name,
                "{subject}": subject,
                "{body_file}": str(tmp),
                "{folder_id}": str(int(folder.get("id") or 0)),
                "{message_id}": str(int(message.get("id") or 0)),
            }
            argv: list[str] = []
            for part in template:
                s = str(part)
                for k, v in mapping.items():
                    s = s.replace(k, v)
                argv.append(s)
            try:
                proc = subprocess.run(
                    argv, capture_output=True, text=True, timeout=timeout, check=False, shell=False
                )
                output = (proc.stderr or "") + ("\n" + proc.stdout if proc.stdout else "")
            except subprocess.TimeoutExpired:
                result = DeliveryResult(
                    status="failed",
                    error_code="assistant_timeout",
                    error_message="对话助手未在 %s 秒内响应；可稍后重试" % _sec_text(timeout),
                )
                _log(settings, "command", result.status, "timeout", started)
                return result
            except (FileNotFoundError, OSError):
                result = DeliveryResult(
                    status="failed",
                    error_code="assistant_cli_missing",
                    error_message="找不到投递命令：请确认 assistant_delivery_command 可执行",
                )
                _log(settings, "command", result.status, "missing", started)
                return result
            if proc.returncode == 0:
                result = DeliveryResult(status="delivered")
                _log(settings, "command", result.status, 0, started)
                return result
            code, msg = classify_failure_output(output, assistant_name)
            if not msg:
                excerpt = redact(output.strip(), settings.secrets.all_values(), 200)
                msg = "投递失败（退出码 %d）：%s" % (proc.returncode, excerpt)
            result = DeliveryResult(status="failed", error_code=code, error_message=msg)
            _log(settings, "command", result.status, proc.returncode, started)
            return result
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass


class MockDelivery(AssistantDelivery):
    """测试/演示实现：不启动子进程；记录到 $WB_HOME/tmp/assistant_delivery_log.jsonl。"""

    def deliver(self, *, assistant_name, folder, message, settings, origin="") -> DeliveryResult:
        started = time.monotonic()
        subject = build_subject(folder)
        body_text = build_body_text(
            assistant_name=assistant_name, folder=folder, message=message, origin=origin or "http://127.0.0.1:8765"
        )
        settings.tmp_dir.mkdir(parents=True, exist_ok=True)
        log_path = settings.tmp_dir / "assistant_delivery_log.jsonl"
        record = {
            "assistant_name": assistant_name,
            "folder_id": int(folder.get("id") or 0),
            "message_id": int(message.get("id") or 0),
            "subject": subject,
            "body": body_text,
            "at": now_iso(),
        }
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass
        mode = os.environ.get("WB_ASSISTANT_DELIVERY_MOCK_RESULT") or str(
            settings.config.get("assistant_delivery_mock_result") or "ok"
        )
        mode = mode.strip().lower()
        if mode == "fail":
            result = DeliveryResult(
                status="failed",
                error_code="assistant_unreachable",
                error_message="投递失败（模拟）：助手不可达",
            )
        elif mode == "timeout":
            timeout = _timeout_s(settings)
            result = DeliveryResult(
                status="failed",
                error_code="assistant_timeout",
                error_message="对话助手未在 %s 秒内响应；可稍后重试" % _sec_text(timeout),
            )
        elif mode == "not_found":
            result = DeliveryResult(
                status="failed",
                error_code="assistant_not_found",
                error_message="对话助手「%s」不存在：请到「本机设置」检查助手名称" % assistant_name,
            )
        else:
            result = DeliveryResult(status="delivered")
            if bool(settings.config.get("assistant_delivery_mock_auto_reply")):
                try:
                    _mock_auto_reply(settings, assistant_name=assistant_name, folder_id=int(folder.get("id") or 0))
                except Exception:
                    pass
        _log(settings, "mock", result.status, None, started)
        return result


def _mock_auto_reply(settings: Settings, *, assistant_name: str, folder_id: int) -> None:
    conn = connect(settings)
    try:
        ts = now_iso()
        with tx(conn):
            conn.execute(
                """INSERT INTO folder_messages(folder_id, sender_type, sender_name, kind, body,
                   meta_json, delivery_status, delivery_attempts, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(folder_id),
                    "assistant",
                    assistant_name,
                    "text",
                    "（模拟助手）已收到",
                    "{}",
                    "not_applicable",
                    0,
                    ts,
                    ts,
                ),
            )
    finally:
        conn.close()


def _log(settings: Settings, backend: str, status: str, exit_code: Any, started: float) -> None:
    ms = int((time.monotonic() - started) * 1000)
    settings.log("assistant_delivery backend=%s status=%s exit=%s ms=%d" % (backend, status, exit_code, ms))


def select_backend(settings: Settings) -> AssistantDelivery:
    env = str(os.environ.get("WB_ASSISTANT_DELIVERY") or "").strip().lower()
    cmd = settings.config.get("assistant_delivery_command") or []
    if env == "mock":
        return MockDelivery()
    if env == "command" or (isinstance(cmd, list) and cmd and env != "orca"):
        return CommandDelivery()
    backend = env or str(settings.config.get("assistant_delivery_backend") or "orca").strip().lower()
    if backend == "mock":
        return MockDelivery()
    if backend == "command":
        return CommandDelivery()
    return OrcaDelivery()


def deliver_for_message(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    message_row: sqlite3.Row | dict,
    assistant_name: str,
    origin: str,
) -> DeliveryResult:
    """对一条主人消息执行投递并回写 folder_messages 投递状态（attempts += 1）。"""
    msg = dict(message_row)
    fid = int(msg["folder_id"])
    folder_row = conn.execute("SELECT * FROM folders WHERE id=?", (fid,)).fetchone()
    project_name = ""
    if folder_row is not None:
        prow = conn.execute("SELECT name FROM projects WHERE id=?", (int(folder_row["project_id"]),)).fetchone()
        if prow is not None:
            project_name = str(prow["name"] or "")
    folder = {
        "id": fid,
        "name": str(folder_row["name"]) if folder_row is not None else "",
        "project_name": project_name,
    }
    message = {
        "id": int(msg["id"]),
        "body": msg.get("body") or "",
        "kind": msg.get("kind") or "text",
        "review_request_id": msg.get("review_request_id"),
    }
    backend = select_backend(settings)
    result = backend.deliver(
        assistant_name=assistant_name, folder=folder, message=message, settings=settings, origin=origin
    )
    ts = now_iso()
    attempts = int(msg.get("delivery_attempts") or 0) + 1
    with tx(conn):
        if result.status == "delivered":
            conn.execute(
                """UPDATE folder_messages SET delivery_status='delivered', delivery_error_code=NULL,
                   delivery_error_message=NULL, delivery_attempts=?, delivered_at=?, updated_at=? WHERE id=?""",
                (attempts, ts, ts, int(msg["id"])),
            )
        else:
            conn.execute(
                """UPDATE folder_messages SET delivery_status='failed', delivery_error_code=?,
                   delivery_error_message=?, delivery_attempts=?, updated_at=? WHERE id=?""",
                (result.error_code, result.error_message, attempts, ts, int(msg["id"])),
            )
    return result


__all__ = [
    "AssistantDelivery",
    "CommandDelivery",
    "DeliveryResult",
    "ERROR_CODES",
    "MockDelivery",
    "NOT_APPLICABLE_MESSAGE",
    "OrcaDelivery",
    "build_body_text",
    "build_subject",
    "classify_failure_output",
    "deliver_for_message",
    "select_backend",
]
