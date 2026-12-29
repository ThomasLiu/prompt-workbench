"""imagegen.py / paid_guard.py 子进程封装（只读查询 + 估价 + 生成调用 + kill/probe）。

- 生图 key 完全不进工作台进程：一律交给 imagegen.py 子进程。
- 所有 stderr/stdout 文本入库/回传前统一脱敏截断（≤500）。
- status/budget 快照做 10s 缓存（TTL 可配），失败时返回 stale 快照。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings
from .util import now_iso, redact, truncate, write_file_0600

# 供测试 monkeypatch 的时钟
def _clock() -> float:
    return time.monotonic()


@dataclass
class RunResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


class PaidError(RuntimeError):
    def __init__(self, code: str, message: str, exit_code: int | None = None, code_name: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.code_name = code_name


class PaidClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._cache: dict[str, Any] | None = None

    # ---------- 基础子进程 ----------
    def redact(self, text: str | None) -> str:
        return redact(text, self.settings.secrets.all_values())

    def _run(self, script: Path, args: list[str], timeout: float | None = None) -> RunResult:
        env = dict(os.environ)
        for k in ("OPC_PAID_DRY_RUN", "OPC_PAID_BOT", "OPC_PAID_KILL", "OPC_PAID_HOME", "OPC_PAID_OWNER"):
            env.pop(k, None)
        cmd = [sys.executable, str(script)] + list(args)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
            return RunResult(proc.returncode, proc.stdout or "", proc.stderr or "")
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
            return RunResult(-1, out, err, timed_out=True)

    def _run_imagegen(self, args: list[str], timeout: float | None = None) -> RunResult:
        return self._run(self.settings.imagegen_path, args, timeout=timeout)

    @staticmethod
    def parse_json_output(stdout: str) -> dict | None:
        text = (stdout or "").strip()
        if not text:
            return None
        try:
            val = json.loads(text)
            if isinstance(val, dict):
                return val
        except Exception:
            pass
        for line in reversed(text.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                val = json.loads(line)
                if isinstance(val, dict):
                    return val
            except Exception:
                continue
        return None

    def parse_error(self, res: RunResult) -> dict[str, Any]:
        payload = self.parse_json_output(res.stderr)
        if payload is None:
            payload = self.parse_json_output(res.stdout)
        out: dict[str, Any] = {
            "exit_code": res.exit_code,
            "code_name": "",
            "message": "",
            "raw": "",
        }
        if isinstance(payload, dict):
            out["code_name"] = str(payload.get("code_name") or "")
            msg = payload.get("error") or payload.get("message") or ""
            out["message"] = self.redact(str(msg))
            if payload.get("exit_code") is not None:
                try:
                    out["exit_code"] = int(payload["exit_code"])
                except Exception:
                    pass
            out["raw"] = payload
        else:
            out["message"] = self.redact(truncate(res.stderr or res.stdout or ("exit %s" % res.exit_code), 500))
        if res.timed_out:
            out["timed_out"] = True
            if not out["message"]:
                out["message"] = "子进程超时"
        if not out["message"]:
            out["message"] = "imagegen 退出码 %s" % res.exit_code
        return out

    # ---------- 只读查询：status / budget / report ----------
    def status(self, force: bool = False) -> dict[str, Any]:
        res = self._run_imagegen(["status", "--json"], timeout=float(self.settings.config.get("paid_status_timeout_s", 20)))
        if res.exit_code != 0:
            raise PaidError("paid_unavailable", "status 失败：%s" % self.parse_error(res)["message"], res.exit_code)
        data = self.parse_json_output(res.stdout)
        if not isinstance(data, dict):
            raise PaidError("paid_unavailable", "status 输出无法解析为 JSON")
        return data

    def budget(self, force: bool = False) -> dict[str, Any]:
        res = self._run_imagegen(["budget", "--json"], timeout=float(self.settings.config.get("paid_status_timeout_s", 20)))
        if res.exit_code != 0:
            raise PaidError("paid_unavailable", "budget 失败：%s" % self.parse_error(res)["message"], res.exit_code)
        data = self.parse_json_output(res.stdout)
        if not isinstance(data, dict):
            raise PaidError("paid_unavailable", "budget 输出无法解析为 JSON")
        return data

    def report(self, since: str | None = None) -> dict[str, Any]:
        args = ["report", "--json"]
        if since:
            args = ["report", "--since", since, "--json"]
        res = self._run_imagegen(args, timeout=float(self.settings.config.get("paid_status_timeout_s", 20)))
        if res.exit_code != 0:
            raise PaidError("paid_unavailable", "report 失败：%s" % self.parse_error(res)["message"], res.exit_code)
        data = self.parse_json_output(res.stdout)
        if not isinstance(data, dict):
            raise PaidError("paid_unavailable", "report 输出无法解析为 JSON")
        return data

    def invalidate_cache(self) -> None:
        self._cache = None

    def snapshot(self, force: bool = False) -> dict[str, Any]:
        """合并 status + budget 快照；缓存 TTL 内直接返回，失败返回 stale。"""
        ttl = float(self.settings.config.get("paid_status_ttl_s", 10.0))
        now = _clock()
        if not force and self._cache is not None and (now - self._cache["mono"]) < ttl:
            return dict(self._cache["data"], stale=False)
        errors: list[str] = []
        status_val = self._cache["data"].get("status") if self._cache else None
        budget_val = self._cache["data"].get("budget") if self._cache else None
        try:
            status_val = self.status()
        except Exception as e:  # noqa: BLE001
            errors.append(self.redact(str(e)))
        try:
            budget_val = self.budget()
        except Exception as e:  # noqa: BLE001
            errors.append(self.redact(str(e)))
        stale = bool(errors and (status_val is not None or budget_val is not None))
        data = self._build_snapshot(status_val, budget_val, errors)
        if status_val is not None and budget_val is not None and not errors:
            self._cache = {"mono": now, "data": data}
        elif errors and self._cache is not None:
            # 保留旧快照内容，标记 stale
            data = self._build_snapshot(status_val, budget_val, errors)
            data["stale"] = True
        return dict(data, stale=stale)

    def _build_snapshot(
        self, status_val: dict | None, budget_val: dict | None, errors: list[str]
    ) -> dict[str, Any]:
        st = status_val or {}
        bud = budget_val or {}
        if not bud and isinstance(st.get("budget"), dict):
            bud = st.get("budget") or {}
        kill = st.get("kill") if isinstance(st.get("kill"), dict) else {}
        return {
            "status": status_val,
            "budget": budget_val,
            "kill_active": bool(kill.get("active")),
            "kill_reason": kill.get("reason"),
            "hard_stops": st.get("hard_stops") if isinstance(st.get("hard_stops"), dict) else {},
            "breakers": st.get("breakers") if isinstance(st.get("breakers"), dict) else {},
            "inflight_pending": st.get("inflight_pending", 0),
            "enabled": st.get("enabled", True),
            "budget_summary": {
                "day": bud.get("day"),
                "total_used": bud.get("total_used"),
                "total_cap": bud.get("total_cap"),
                "daily_used": bud.get("daily_used"),
                "daily_cap": bud.get("daily_cap"),
                "per_bot": bud.get("per_bot") or {},
                "single_image_cap": bud.get("single_image_cap"),
                "approval_threshold_cny": bud.get("approval_threshold_cny"),
            },
            "fetched_at": now_iso(),
            "stale": False,
            "error": "; ".join(errors) if errors else None,
        }

    # ---------- 估价 / 生成 ----------
    def estimate(
        self,
        *,
        paid_bot: str,
        positive: str,
        size: str,
        mode: str = "t2i",
        ref_paths: list[Path] | None = None,
    ) -> dict[str, Any]:
        tmp_name = "estimate-%s.txt" % uuid.uuid4().hex
        prompt_path = self.settings.tmp_dir / tmp_name
        write_file_0600(prompt_path, positive.encode("utf-8"))
        try:
            args = [
                "--json",
                "--task-key",
                "wb/estimate",
                "--bot",
                paid_bot or "bot-12",
                "--prompt-file",
                str(prompt_path),
                "--size",
                str(size),
                "--mode",
                mode or "t2i",
                "--n",
                "1",
                "--dry-run",
            ]
            for p in ref_paths or []:
                args += ["--image", str(p)]
            res = self._run_imagegen(
                args, timeout=float(self.settings.config.get("paid_status_timeout_s", 20))
            )
            if res.exit_code != 0:
                err = self.parse_error(res)
                raise PaidError(
                    "estimate_failed",
                    err["message"],
                    err.get("exit_code"),
                    err.get("code_name", ""),
                )
            data = self.parse_json_output(res.stdout)
            if not isinstance(data, dict):
                raise PaidError("estimate_failed", "dry-run 输出无法解析为 JSON")
            return data
        finally:
            try:
                prompt_path.unlink()
            except OSError:
                pass

    def probe(self, paid_bot: str) -> dict[str, Any]:
        res = self._run_imagegen(
            ["probe", "--bot", paid_bot or "bot-12", "--json"],
            timeout=float(self.settings.config.get("paid_status_timeout_s", 20)),
        )
        if res.exit_code == 0:
            data = self.parse_json_output(res.stdout) or {}
            return {"ok": True, "detail": data, "exit_code": 0}
        err = self.parse_error(res)
        return {"ok": False, "detail": err["message"], "exit_code": err.get("exit_code", res.exit_code)}

    def kill(self, reason: str) -> dict[str, Any]:
        res = self._run(
            self.settings.paid_guard_path,
            ["kill", "--as-owner", "--reason", str(reason or "workbench kill")],
            timeout=float(self.settings.config.get("paid_status_timeout_s", 20)),
        )
        self.invalidate_cache()
        if res.exit_code != 0:
            err = self.parse_error(res)
            return {"ok": False, "exit_code": res.exit_code, "message": err["message"]}
        return {"ok": True, "exit_code": 0, "message": "kill 已写入"}
