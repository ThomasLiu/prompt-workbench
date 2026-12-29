"""paid_imagegen 后端：构造 imagegen.py 参数与退出码映射（§4.4）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..config import Settings


def build_args(
    settings: Settings,
    *,
    task_key: str,
    prompt_file: Path,
    size: str,
    mode: str,
    ref_paths: list[Path],
    out_path: Path | None,
    paid_bot: str = "bot-12",
    approval_id: str | None = None,
    dry_run: bool = False,
    n: int = 1,
) -> list[str]:
    args: list[str] = [
        str(settings.imagegen_path),
        "--json",
        "--task-key",
        str(task_key),
        "--bot",
        str(paid_bot or "bot-12"),
        "--prompt-file",
        str(prompt_file),
        "--size",
        str(size),
        "--mode",
        str(mode or "t2i"),
        "--n",
        str(int(n)),
    ]
    if out_path is not None:
        args += ["--out", str(out_path)]
    for p in ref_paths or []:
        args += ["--image", str(p)]
    if approval_id:
        args += ["--approval", str(approval_id)]
    if dry_run:
        args.append("--dry-run")
    return args


def map_exit(exit_code: int, err: dict[str, Any] | None = None) -> tuple[str, str, str]:
    """返回 (item_status, error_code, error_message)。exit 15 时 item_status='requeue'。"""
    err = err or {}
    code_name = str(err.get("code_name") or "").upper()
    msg = str(err.get("message") or "").strip()
    if exit_code == 2:
        return "failed", "E_USAGE", msg or "参数非法（exit 2）"
    if exit_code == 10:
        return "failed", "E_INTERNAL", msg or "内部错误（exit 10）"
    if exit_code == 11:
        return "failed", "E_ALLOWLIST", msg or "bot 不在白名单（exit 11）"
    if exit_code == 12:
        return "failed", "E_KILLED", msg or "KILL 已启用（exit 12）"
    if exit_code == 13:
        return "failed", "E_BUDGET", msg or "预算超限（exit 13）"
    if exit_code == 14:
        return "failed", "E_APPROVAL", msg or "需要审批（exit 14）"
    if exit_code == 15:
        return "requeue", "E_RATE", msg or "限频或并发（exit 15）"
    if exit_code == 16:
        low = msg.lower()
        if "硬停" in msg or "hardstop" in low or "hard_stop" in low or "overdue" in low:
            return "failed", "E_HARDSTOP", msg or "provider 硬停（exit 16）"
        return "failed", "E_BREAKER", msg or "断路器打开（exit 16）"
    if exit_code == 17:
        # 真实 imagegen.py 超时文案为 "timed out（provider=...）"（带空格），需同时匹配 timed out / timeout / 超时
        text = "%s %s" % (msg, code_name)
        if err.get("timed_out") or re.search(r"timed?\s*out|timeout|超时", text, re.I):
            return "uncertain", "E_UPSTREAM", msg or "上游超时（exit 17，可能已计费）"
        return "failed", "E_UPSTREAM", msg or "上游失败（exit 17）"
    if exit_code == -1 and err.get("timed_out"):
        return "uncertain", "E_UPSTREAM", "子进程超时，可能已计费，请到账本核对"
    return "failed", "E_INTERNAL", msg or ("imagegen 退出码 %s" % exit_code)
