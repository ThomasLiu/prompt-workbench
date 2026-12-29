#!/usr/bin/env python3
"""测试用 fake imagegen.py / paid_guard.py（纯标准库）。

- 支持子命令/形态：gen（默认）、status --json、budget --json、report --json、probe --json、
  kill --as-owner --reason ...
- 行为由 $FAKE_DIR/behavior.json 控制（每次调用重新读取）；状态在 $FAKE_DIR/state.json；
  调用记录追加到 $FAKE_DIR/calls.jsonl。
- 不发起任何网络请求、不读写真实付费目录。
"""

from __future__ import annotations

import json
import os
import struct
import sys
import time
import uuid
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
EXIT_NAMES = {
    0: "OK",
    2: "USAGE_OR_CONFIG",
    10: "INTERNAL_ERROR",
    11: "BLOCKED_ALLOWLIST",
    12: "BLOCKED_KILL",
    13: "BLOCKED_BUDGET",
    14: "BLOCKED_APPROVAL",
    15: "BLOCKED_RATE_OR_CONCURRENCY",
    16: "BLOCKED_BREAKER_OR_HARDSTOP",
    17: "UPSTREAM_FAILURE_OR_MISSING_KEY",
}
DEFAULT_ERRORS = {
    2: "参数或用法错误（fake）",
    10: "内部错误（fake）",
    11: "bot 不在白名单（fake）",
    12: "KILL 文件存在（fake）",
    13: "今日额度已用完（fake）",
    14: "需要审批（fake）",
    15: "限频或并发限制（fake）",
    16: "seedream 硬停中（AccountOverdueError 403，fake）",
    17: "上游请求失败（fake）",
}


def fake_dir() -> Path:
    d = os.environ.get("FAKE_DIR")
    p = Path(d) if d else Path(os.environ.get("TMPDIR", "/tmp")) / "fake-imagegen-default"
    p.mkdir(parents=True, exist_ok=True)
    return p


def deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def behavior() -> dict:
    return load_json(fake_dir() / "behavior.json", {}) or {}


def load_state() -> dict:
    return load_json(fake_dir() / "state.json", {}) or {}


def save_state(state: dict) -> None:
    save_json(fake_dir() / "state.json", state)


def log_call(record: dict) -> None:
    with open(fake_dir() / "calls.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def parse_args(argv: list[str]) -> tuple[str | None, dict]:
    """返回 (subcommand 或 None, opts)。"""
    sub = None
    if argv and argv[0] in ("gen", "status", "budget", "report", "probe", "kill", "unkill"):
        sub = argv[0]
        argv = argv[1:]
    opts: dict = {"image": []}
    i = 0
    while i < len(argv):
        a = argv[i]
        if not a.startswith("--"):
            i += 1
            continue
        if "=" in a:
            k, v = a[2:].split("=", 1)
            has_val = True
        else:
            k = a[2:]
            v = None
            has_val = False
        if k in ("dry-run", "json", "as-owner", "owner-ok", "help"):
            opts[k.replace("-", "_")] = True
            i += 1
            continue
        if not has_val:
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                v = argv[i + 1]
                i += 2
            else:
                opts[k.replace("-", "_")] = True
                i += 1
                continue
        else:
            i += 1
        key = k.replace("-", "_")
        if key == "image":
            opts["image"].append(v)
        else:
            opts[key] = v
    return sub, opts


def today() -> str:
    return datetime.now(TZ).date().isoformat()


def default_status() -> dict:
    state = load_state()
    killed = bool(state.get("fake_kill_active"))
    reason = state.get("fake_kill_reason") if killed else None
    return {
        "home": str(fake_dir()),
        "enabled": True,
        "kill": {"active": killed, "reason": reason},
        "hard_stops": {},
        "breakers": {
            "minimax": {
                "state": "closed",
                "consecutive_failures": 0,
                "open_count": 0,
                "opened_at": None,
                "cooldown_s": 0,
                "probe_call_id": None,
            },
            "seedream": {
                "state": "closed",
                "consecutive_failures": 0,
                "open_count": 0,
                "opened_at": None,
                "cooldown_s": 0,
                "probe_call_id": None,
            },
        },
        "inflight_pending": 0,
        "budget": {
            "total_used": 0.0,
            "total_cap": 15.0,
            "daily_used": 0.0,
            "daily_cap": 5.0,
            "day": today(),
            "per_bot": {
                "bot-12": {
                    "name": "希尔施",
                    "daily_used": 0.0,
                    "daily_cap": 3.0,
                    "total_used": 0.0,
                    "total_cap": 10.0,
                }
            },
            "soft_alert_ratios": [0.5, 0.8, 1.0],
        },
    }


def default_budget() -> dict:
    return {
        "day": today(),
        "total_used": 0.0,
        "total_cap": 15.0,
        "daily_used": 0.0,
        "daily_cap": 5.0,
        "single_image_cap": 0.23,
        "approval_threshold_cny": 0.5,
        "per_bot": {
            "bot-12": {
                "daily_used": 0.0,
                "daily_cap": 3.0,
                "total_used": 0.0,
                "total_cap": 10.0,
            }
        },
    }


def unit_cost(size: str, beh: dict) -> float:
    costs = {
        "1K": 0.1430,
        "1.5K": 0.1531,
        "2K": 0.1531,
        "4K": 0.2261,
        "default": 0.13,
    }
    costs.update(beh.get("cost_by_size") or {})
    return float(costs.get(str(size), costs["default"]))


def make_png(width: int, height: int, seed: int) -> bytes:
    r = 40 + (seed * 53) % 180
    g = 60 + (seed * 97) % 150
    b = 80 + (seed * 29) % 140
    row = b"\x00" + bytes([r, g, b]) * width
    raw = row * height

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


import hashlib


def emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")


def emit_error(code: int, message: str, extra: dict | None = None) -> None:
    payload = {
        "ok": False,
        "exit_code": code,
        "code_name": EXIT_NAMES.get(code, ""),
        "error": message,
    }
    if extra:
        payload.update(extra)
    sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")


def main(argv: list[str]) -> int:
    sub, opts = parse_args(argv)
    beh = behavior()
    kind = sub or ("dry_run" if opts.get("dry_run") else "gen")
    if kind == "gen" and opts.get("dry_run"):
        kind = "dry_run"

    prompt_content = ""
    prompt_file = opts.get("prompt_file")
    if prompt_file:
        try:
            prompt_content = Path(str(prompt_file)).read_text(encoding="utf-8")
        except Exception:
            prompt_content = ""
    elif opts.get("prompt") is not None:
        prompt_content = str(opts.get("prompt"))

    prompt_file_mode = None
    if prompt_file and Path(str(prompt_file)).is_file():
        try:
            prompt_file_mode = os.stat(str(prompt_file)).st_mode & 0o777
        except OSError:
            prompt_file_mode = None
    record = {
        "kind": kind,
        "argv": list(argv),
        "sub": sub,
        "env": {
            k: os.environ.get(k)
            for k in ("OPC_PAID_KILL", "OPC_PAID_HOME", "OPC_PAID_OWNER", "OPC_PAID_DRY_RUN", "OPC_PAID_BOT")
        },
        "prompt_file_mode": prompt_file_mode,
        "prompt_file_exists_before": bool(prompt_file and Path(str(prompt_file)).is_file()),
        "task_key": opts.get("task_key"),
        "bot": opts.get("bot"),
        "size": opts.get("size"),
        "mode": opts.get("mode", "auto"),
        "n": int(opts.get("n", 1)) if str(opts.get("n", 1)).lstrip("-").isdigit() else opts.get("n"),
        "out": opts.get("out"),
        "prompt": opts.get("prompt"),
        "prompt_file": prompt_file,
        "prompt_content": prompt_content,
        "images": opts.get("image") or [],
        "approval": opts.get("approval"),
        "dry_run": bool(opts.get("dry_run")),
        "as_owner": bool(opts.get("as_owner")),
        "reason": opts.get("reason"),
        "ts": time.time(),
    }
    log_call(record)

    if sub == "status":
        if beh.get("status_exit", 0):
            emit_error(int(beh["status_exit"]), beh.get("status_message", "status failed"))
            return int(beh["status_exit"])
        emit(deep_merge(default_status(), beh.get("status_override") or {}))
        return 0
    if sub == "budget":
        if beh.get("budget_exit", 0):
            emit_error(int(beh["budget_exit"]), beh.get("budget_message", "budget failed"))
            return int(beh["budget_exit"])
        emit(deep_merge(default_budget(), beh.get("budget_override") or {}))
        return 0
    if sub == "report":
        rep = {
            "since": opts.get("since"),
            "until": opts.get("until"),
            "totals": {"cost": 0.0, "calls": 0},
            "rows": [],
        }
        rep = deep_merge(rep, beh.get("report_override") or {})
        emit(rep)
        return 0
    if sub == "probe":
        code = int(beh.get("probe_exit", 0))
        if code:
            emit_error(code, beh.get("probe_message", DEFAULT_ERRORS.get(code, "probe failed")))
            return code
        emit(
            deep_merge(
                {
                    "probe": "auth_ok",
                    "provider": "seedream",
                    "model": "doubao-seedream-5-5-261028",
                    "cost": 0.0,
                    "charged": False,
                    "http_status": 400,
                    "provider_error_code": "MissingParameter",
                    "provider_request_id": None,
                    "bot": opts.get("bot"),
                    "note": "鉴权通过（400 MissingParameter，不计费）",
                },
                beh.get("probe_output") or {},
            )
        )
        return 0
    if sub == "kill":
        code = int(beh.get("kill_exit", 0))
        if code:
            emit_error(code, beh.get("kill_message", "kill failed"))
            return code
        state = load_state()
        state["fake_kill_active"] = True
        state["fake_kill_reason"] = opts.get("reason")
        save_state(state)
        emit({"ok": True, "kill": True, "reason": opts.get("reason")})
        return 0
    if sub == "unkill":
        state = load_state()
        state["fake_kill_active"] = False
        state["fake_kill_reason"] = None
        save_state(state)
        emit({"ok": True})
        return 0

    # ---- dry-run / gen ----
    state = load_state()
    if opts.get("dry_run"):
        code = int(beh.get("dry_run_exit", 0))
        if code:
            emit_error(code, beh.get("dry_run_message", DEFAULT_ERRORS.get(code, "dry-run failed")))
            return code
        size = str(opts.get("size") or "1.5K")
        unit = unit_cost(size, beh)
        emit(
            {
                "call_id": "fake-dry-%s" % uuid.uuid4().hex[:10],
                "provider": "minimax",
                "model": "MiniMax-H3-Image",
                "cost": 0.0,
                "cached": False,
                "route_fallback": False,
                "dry_run": True,
                "est_cost": unit,
                "out": opts.get("out"),
                "sha256": None,
                "n": 1,
                "size": size,
                "mode": opts.get("mode") or "auto",
                "task_key": opts.get("task_key"),
                "bot": opts.get("bot"),
                "attempt": 0,
                "accepted_image": "caller-asserted" if opts.get("mode") == "edit" else None,
                "ref_sha256": [],
            }
        )
        return 0

    idx = int(state.get("gen_calls", 0))
    queue = beh.get("exit_queue")
    if isinstance(queue, list) and idx < len(queue):
        code = int(queue[idx] or 0)
    else:
        code = int(beh.get("exit_code", 0))
    state["gen_calls"] = idx + 1
    save_state(state)

    if code != 0:
        msg = beh.get("stderr_message") or DEFAULT_ERRORS.get(code, "fake error exit %d" % code)
        emit_error(code, msg)
        return code

    width = int(beh.get("png_width", 32))
    height = int(beh.get("png_height", 32))
    png = make_png(width, height, idx + 1)
    out_arg = opts.get("out")
    if not out_arg:
        emit_error(2, "缺少 --out（fake）")
        return 2
    out_path = Path(str(out_arg))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png)
    sha = hashlib.sha256(png).hexdigest()
    cached = bool(beh.get("cached", False))
    cost = 0.0 if cached else float(beh.get("cost_override", unit_cost(str(opts.get("size") or "1.5K"), beh)))
    call_id = "fake-call-%d-%s" % (idx + 1, uuid.uuid4().hex[:10])
    mode_raw = opts.get("mode") or "auto"
    mode = "t2i" if mode_raw == "auto" else mode_raw
    emit(
        {
            "call_id": call_id,
            "provider": beh.get("provider", "minimax"),
            "model": beh.get("model", "MiniMax-H3-Image"),
            "cost": cost,
            "cached": cached,
            "route_fallback": bool(beh.get("route_fallback", False)),
            "out": str(out_path),
            "sha256": sha,
            "outs": [{"path": str(out_path), "sha256": sha}],
            "n": 1,
            "size": opts.get("size") or "1.5K",
            "mode": mode,
            "task_key": opts.get("task_key"),
            "bot": opts.get("bot"),
            "attempt": idx + 1,
            "accepted_image": "caller-asserted" if mode == "edit" else None,
            "ref_sha256": [],
        }
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(json.dumps({"ok": False, "exit_code": 10, "code_name": "INTERNAL_ERROR", "error": "fake error: %s" % e}, ensure_ascii=False) + "\n")
        sys.exit(10)
