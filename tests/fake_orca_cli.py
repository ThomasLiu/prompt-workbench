#!/usr/bin/env python3
"""测试用 fake orca CLI（模拟 `orca orchestration send`）。

- 解析 `--to bot:<名>`、`--type`、`--subject`、`--body-file`。
- 环境变量 FAKE_ORCA_MODE=ok|not_found|timeout|fail 控制行为。
- 调用参数追加写入 $FAKE_ORCA_DIR/calls.jsonl（供断言）。
- 不发起任何网络请求、不调用真实 Orca。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def _dir() -> Path:
    d = os.environ.get("FAKE_ORCA_DIR")
    p = Path(d) if d else Path(os.environ.get("TMPDIR", "/tmp")) / "fake-orca-default"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _log(record: dict) -> None:
    with open(_dir() / "calls.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "orchestration" and argv[1] == "send":
        argv = argv[2:]
    opts: dict[str, str] = {}
    flags: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            k = a[2:]
            if "=" in k:
                k, v = k.split("=", 1)
                opts[k] = v
                i += 1
            elif i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                opts[k] = argv[i + 1]
                i += 2
            else:
                flags.append(k)
                i += 1
        else:
            flags.append(a)
            i += 1
    body_file = opts.get("body-file") or opts.get("body_file")
    body = ""
    if body_file and Path(body_file).is_file():
        try:
            body = Path(body_file).read_text(encoding="utf-8")
        except OSError:
            body = ""
    to = opts.get("to", "")
    record = {
        "to": to,
        "bot": to[4:] if to.startswith("bot:") else "",
        "type": opts.get("type", ""),
        "subject": opts.get("subject", ""),
        "body": body,
        "argv": list(argv),
    }
    _log(record)
    mode = (os.environ.get("FAKE_ORCA_MODE") or "ok").strip().lower()
    if mode == "timeout":
        time.sleep(float(os.environ.get("FAKE_ORCA_SLEEP_S", "3.0")))
        return 0
    if mode == "not_found":
        sys.stderr.write("error: bot %s not found\n" % record["bot"])
        return 3
    if mode == "fail":
        sys.stderr.write("error: orchestration send failed: connection refused\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
