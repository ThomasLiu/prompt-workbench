"""单 worker 串行生成队列（§4.3）：

- 单 asyncio 任务，一次处理一个 generation_item；按 (generation_id, idx) 顺序，保证批次内第 1 张先出。
- paid_imagegen 每张一次子进程调用（n=1，共享 task_key），本地节流（默认 10s）；exit 15 回队（not_before）。
- http_json / comfyui 每张一次同步 HTTP 调用（放线程池执行，避免阻塞事件循环）。
- 所有失败消息脱敏截断后再入库；日志/审计不含 prompt 正文。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

from .backends import comfyui as comfyui_backend
from .backends import http_json as http_json_backend
from .backends import paid_imagegen as paid_backend
from .config import Settings
from .db import connect, tx
from .paid import PaidClient, RunResult
from .services import images as images_svc
from .services.generations import compute_generation_status
from .services.audit import audit_event
from .util import (
    MIME_EXT,
    image_dimensions,
    now_dt,
    now_iso,
    now_iso_precise,
    redact,
    sha256_bytes,
    sniff_image_mime,
    truncate,
    write_file_0600,
)


def save_output_bytes(settings: Settings, generation_id: int, idx: int, data: bytes) -> dict[str, Any]:
    mime = sniff_image_mime(data) or "application/octet-stream"
    ext = MIME_EXT.get(mime, "bin")
    sha = sha256_bytes(data)
    now = now_dt()
    rel = "outputs/%04d/%02d/%d/%d-%s.%s" % (now.year, now.month, int(generation_id), int(idx), sha[:8], ext)
    target = settings.home / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    for d in (settings.outputs_dir, target.parent):
        with suppress(OSError):
            os.chmod(str(d), 0o700)
    write_file_0600(target, data)
    width, height = image_dimensions(data, mime if mime != "application/octet-stream" else None)
    return {
        "output_rel_path": rel,
        "sha256": sha,
        "bytes": len(data),
        "width": width,
        "height": height,
        "mime": mime,
    }


class GenerationQueue:
    def __init__(self, settings: Settings, paid: PaidClient):
        self.settings = settings
        self.paid = paid
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._wake: asyncio.Event | None = None
        self._last_paid_call: float | None = None
        self._model_last_call: dict[str, float] = {}
        self._model_call_times: dict[str, list[float]] = {}

    # ---------- 生命周期 ----------
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="wb-generation-worker")

    async def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._wake is not None:
            self._wake.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    def wake(self) -> None:
        if self._wake is None:
            return
        loop = self._loop
        try:
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(self._wake.set)
            else:
                self._wake.set()
        except Exception:
            pass

    async def _run(self) -> None:
        assert self._stop is not None and self._wake is not None
        poll = float(self.settings.config.get("queue_poll_interval_s", 0.25))
        while not self._stop.is_set():
            try:
                processed = await self._process_next()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.settings.log(
                    "queue worker error: %s" % redact(str(exc), self.settings.secrets.all_values(), 300),
                    level=40,
                )
                processed = False
            if processed:
                continue
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=poll)
            except asyncio.TimeoutError:
                pass

    # ---------- 取任务 ----------
    def _fetch_next_item(self) -> dict[str, Any] | None:
        conn = connect(self.settings)
        try:
            row = conn.execute(
                """SELECT i.*, g.prompt_id, g.prompt_version_id, g.model_config_id, g.model_key,
                          g.model_snapshot_json, g.prompt_positive_snapshot, g.prompt_negative_snapshot,
                          g.params_json, g.ref_upload_ids_json, g.mode, g.task_key, g.requested_n
                   FROM generation_items i JOIN generations g ON g.id = i.generation_id
                   WHERE i.status='queued' AND (i.not_before IS NULL OR i.not_before <= ?)
                   ORDER BY i.generation_id ASC, i.idx ASC LIMIT 1""",
                (now_iso_precise(),),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    async def _throttle_http(self, snapshot: dict[str, Any]) -> None:
        """http_json/comfyui 模型级限频：min_interval_s + max_per_minute 滑动窗口（单 worker 天然并发=1）。"""
        rate = (snapshot.get("backend_config") or {}).get("rate") or {}
        key = str(snapshot.get("key") or "")
        mi = float(rate.get("min_interval_s", 0) or 0)
        mpm = int(rate.get("max_per_minute") or 0)
        if mi > 0:
            last = self._model_last_call.get(key)
            if last is not None:
                wait = last + mi - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(min(wait, 120.0))
        if mpm > 0:
            times = self._model_call_times.setdefault(key, [])
            while True:
                now = time.monotonic()
                times[:] = [t for t in times if now - t < 60.0]
                if len(times) < mpm:
                    break
                wait = 60.0 - (now - times[0]) + 0.01
                if wait <= 0:
                    wait = 0.01
                await asyncio.sleep(min(wait, 120.0))

    def _record_http_call(self, key: str) -> None:
        now = time.monotonic()
        self._model_last_call[key] = now
        self._model_call_times.setdefault(key, []).append(now)

    async def _process_next(self) -> bool:
        item = self._fetch_next_item()
        if not item:
            return False
        settings = self.settings
        snapshot = {}
        try:
            snapshot = json.loads(item.get("model_snapshot_json") or "{}")
        except Exception:
            snapshot = {}
        params = {}
        try:
            params = json.loads(item.get("params_json") or "{}")
        except Exception:
            params = {}
        backend_kind = snapshot.get("backend_kind") or "paid_imagegen"

        # 本地节流：paid 全局 min_interval；http_json 模型级 min_interval
        if backend_kind == "paid_imagegen":
            min_interval = float(settings.config.get("throttle_min_interval_s", 10.0))
            if self._last_paid_call is not None and min_interval > 0:
                wait = self._last_paid_call + min_interval - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(min(wait, 120.0))
        else:
            await self._throttle_http(snapshot)

        # claim（重新检查 status='queued'，避免节流等待期间被取消）
        conn = connect(settings)
        try:
            with tx(conn):
                cur = conn.execute(
                    "UPDATE generation_items SET status='running', spawn_count=spawn_count+1, started_at=? "
                    "WHERE id=? AND status='queued'",
                    (now_iso(), int(item["id"])),
                )
                if cur.rowcount == 0:
                    return True
                conn.execute(
                    "UPDATE generations SET status='running', started_at=COALESCE(started_at, ?) "
                    "WHERE id=? AND status IN ('queued','running')",
                    (now_iso(), int(item["generation_id"])),
                )
            item_row = conn.execute("SELECT * FROM generation_items WHERE id=?", (int(item["id"]),)).fetchone()
            item = {**item, **dict(item_row)}
            ref_ids = json.loads(item.get("ref_upload_ids_json") or "[]")
            ref_paths = []
            for rid in ref_ids:
                try:
                    urow = conn.execute("SELECT * FROM uploads WHERE id=?", (int(rid),)).fetchone()
                    if urow:
                        ref_paths.append(images_svc.resolve_upload_path(settings, urow))
                except Exception:
                    pass
        finally:
            conn.close()

        positive = item.get("prompt_positive_snapshot") or ""
        negative = item.get("prompt_negative_snapshot") or ""
        mode = item.get("mode") or "t2i"
        outcome: dict[str, Any]
        try:
            if backend_kind == "paid_imagegen":
                outcome = await asyncio.to_thread(
                    self._execute_paid, item, snapshot, params, positive, ref_paths, mode
                )
                self._last_paid_call = time.monotonic()
                if outcome.get("status") == "requeue":
                    self.settings.log(
                        "item rate-limited generation=%s item=%s exit=%s"
                        % (item["generation_id"], item["id"], outcome.get("exit_code"))
                    )
            else:
                outcome = await asyncio.to_thread(
                    self._execute_http, item, snapshot, params, positive, negative, ref_paths, mode
                )
                self._record_http_call(str(snapshot.get("key") or ""))
        except Exception as exc:  # noqa: BLE001
            msg = redact(str(exc), settings.secrets.all_values())
            outcome = {"status": "failed", "error_code": "E_INTERNAL", "error_message": msg or "内部错误"}

        self._apply_outcome(item, outcome)
        return True

    # ---------- paid 执行 ----------
    def _execute_paid(
        self,
        item: dict[str, Any],
        snapshot: dict[str, Any],
        params: dict[str, Any],
        positive: str,
        ref_paths: list[Path],
        mode: str,
    ) -> dict[str, Any]:
        settings = self.settings
        tmp_prompt = settings.tmp_dir / ("prompt-%s.txt" % uuid.uuid4().hex)
        tmp_out = settings.tmp_dir / "out" / ("%s-%s-%s.img" % (item["generation_id"], item["idx"], uuid.uuid4().hex[:8]))
        try:
            settings.tmp_dir.mkdir(parents=True, exist_ok=True)
            with suppress(OSError):
                os.chmod(str(settings.tmp_dir), 0o700)
            tmp_out.parent.mkdir(parents=True, exist_ok=True)
            with suppress(OSError):
                os.chmod(str(tmp_out.parent), 0o700)
            write_file_0600(tmp_prompt, (positive or "").encode("utf-8"))
            backend_cfg = snapshot.get("backend_config") or {}
            paid_bot = str(backend_cfg.get("paid_bot") or "bot-12")
            size = str(params.get("size") or "1.5K")
            args = paid_backend.build_args(
                settings,
                task_key=item["task_key"],
                prompt_file=tmp_prompt,
                size=size,
                mode=mode,
                ref_paths=ref_paths,
                out_path=tmp_out,
                paid_bot=paid_bot,
                approval_id=snapshot.get("_approval_id"),
                n=1,
            )
            env = dict(os.environ)
            for k in ("OPC_PAID_DRY_RUN", "OPC_PAID_BOT", "OPC_PAID_KILL", "OPC_PAID_HOME", "OPC_PAID_OWNER"):
                env.pop(k, None)
            timeout = float(settings.config.get("imagegen_timeout_s", 690.0))
            try:
                proc = subprocess.run(
                    [sys.executable] + args,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=env,
                    check=False,
                )
                res = RunResult(proc.returncode, proc.stdout or "", proc.stderr or "")
            except subprocess.TimeoutExpired as e:
                res = RunResult(-1, "", "", timed_out=True)
                _ = e
            settings.log(
                "paid item generation=%s item=%s exit=%s"
                % (
                    item["generation_id"],
                    item["id"],
                    15 if res.timed_out else res.exit_code,
                )
            )
            if res.timed_out:
                return {
                    "status": "uncertain",
                    "error_code": "E_UPSTREAM",
                    "error_message": "调用超时，可能已计费，请到账本核对",
                    "exit_code": -1,
                }
            if res.exit_code == 0:
                payload = PaidClient.parse_json_output(res.stdout) or {}
                out_path = Path(str(payload.get("out") or tmp_out))
                if not out_path.is_file() or out_path.stat().st_size == 0:
                    out_path = tmp_out
                if not out_path.is_file() or out_path.stat().st_size == 0:
                    return {
                        "status": "failed",
                        "error_code": "E_UPSTREAM",
                        "error_message": "imagegen 成功退出但未找到产物文件",
                        "exit_code": 0,
                    }
                data = out_path.read_bytes()
                saved = save_output_bytes(settings, item["generation_id"], item["idx"], data)
                cached = bool(payload.get("cached"))
                cost = 0.0 if cached else float(payload.get("cost") or 0)
                fixed = {
                    "status": "succeeded",
                    "provider": payload.get("provider"),
                    "model": payload.get("model"),
                    "call_id": payload.get("call_id"),
                    "route_fallback": 1 if payload.get("route_fallback") else 0,
                    "cached": 1 if cached else 0,
                    "size": payload.get("size") or size,
                    "cost_cny": cost,
                    "error_code": None,
                    "error_message": None,
                    "exit_code": 0,
                }
                fixed.update(saved)
                return fixed
            err = self.paid.parse_error(res)
            if res.exit_code == 15:
                return {
                    "status": "requeue",
                    "error_code": "E_RATE",
                    "error_message": err.get("message") or "限频或并发",
                    "exit_code": 15,
                }
            status, ecode, emsg = paid_backend.map_exit(res.exit_code, err)
            return {
                "status": status,
                "error_code": ecode,
                "error_message": truncate(self.paid.redact(emsg), 500),
                "exit_code": res.exit_code,
            }
        finally:
            # P2-17: 无论成功、失败还是异常（如落盘抛错），prompt 临时文件与 tmp 输出文件都在这里清理
            for p in (tmp_prompt, tmp_out):
                with suppress(OSError):
                    p.unlink()

    # ---------- http_json / comfyui 执行 ----------
    def _execute_http(
        self,
        item: dict[str, Any],
        snapshot: dict[str, Any],
        params: dict[str, Any],
        positive: str,
        negative: str,
        ref_paths: list[Path],
        mode: str,
    ) -> dict[str, Any]:
        settings = self.settings
        model_cfg = {
            "key": snapshot.get("key"),
            "display_name": snapshot.get("display_name"),
            "backend_kind": snapshot.get("backend_kind"),
            "provider": snapshot.get("provider"),
            "model_name": snapshot.get("model_name"),
            "capabilities": snapshot.get("capabilities") or {},
            "params_schema": snapshot.get("params_schema") or {},
            "default_params": snapshot.get("default_params") or {},
            "backend_config": snapshot.get("backend_config") or {},
            "secret_source": snapshot.get("secret_source") or "file",
        }
        raw_rt = params.get("raw_passthrough") if isinstance(params.get("raw_passthrough"), dict) else None
        # 每张一次调用（fan-out），请求体里的 n 固定为 1
        call_params = dict(params)
        call_params["n"] = 1
        kind = snapshot.get("backend_kind")
        try:
            if kind == "comfyui":
                backend_cfg = snapshot.get("backend_config") or {}
                adapter = comfyui_backend.ComfyUIAdapter(
                    str(backend_cfg.get("base_url") or ""),
                    timeout_s=float(backend_cfg.get("timeout_s", 30)),
                )
                res = adapter.execute(
                    model_cfg,
                    params=call_params,
                    positive=positive,
                    negative=negative,
                    secrets=settings.secrets,
                    timeout_s=float(backend_cfg.get("poll_timeout_s", 120)),
                )
            else:
                res = http_json_backend.execute(
                    model_cfg,
                    params=call_params,
                    positive=positive,
                    negative=negative,
                    ref_paths=ref_paths,
                    secrets=settings.secrets,
                    raw_passthrough=raw_rt,
                )
        except Exception as exc:  # HttpJsonError / ComfyUIError / SecretMissing / 其他
            if getattr(exc, "timed_out", False) or isinstance(exc, httpx.TimeoutException):
                # 超时 → 不确定（可能已计费）：不自动重试，流水按 uncertain_n 记账并标待核对（§8.3）
                return {
                    "status": "uncertain",
                    "error_code": "E_UPSTREAM",
                    "error_message": "调用超时，可能已计费，请核对",
                }
            code = getattr(exc, "code", "E_UPSTREAM") or "E_UPSTREAM"
            if code == "raw_passthrough_invalid":
                code = "E_USAGE"
            msg = redact(str(exc), settings.secrets.all_values())
            return {
                "status": "failed",
                "error_code": code,
                "error_message": truncate(msg, 500),
            }
        images = res.get("images") or []
        if not images:
            return {"status": "failed", "error_code": "E_UPSTREAM", "error_message": "后端未返回图片"}
        data = images[0]
        try:
            saved = save_output_bytes(settings, item["generation_id"], item["idx"], data)
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "failed",
                "error_code": "E_UPSTREAM",
                "error_message": "产物落盘失败：%s" % type(exc).__name__,
            }
        out = {
            "status": "succeeded",
            "provider": res.get("provider") or kind,
            "model": res.get("model") or snapshot.get("model_name"),
            "call_id": res.get("call_id"),
            "route_fallback": 0,
            "cached": 0,
            "size": res.get("size") or params.get("size"),
            "cost_cny": float(res.get("cost_cny") or 0),
            "error_code": None,
            "error_message": None,
        }
        out.update(saved)
        return out

    # ---------- 落库 ----------
    def _apply_outcome(self, item: dict[str, Any], outcome: dict[str, Any]) -> None:
        settings = self.settings
        gid = int(item["generation_id"])
        iid = int(item["id"])
        status = outcome.get("status")
        ts = now_iso()
        conn = connect(settings)
        try:
            with tx(conn):
                spawn_count = int(
                    conn.execute("SELECT spawn_count FROM generation_items WHERE id=?", (iid,)).fetchone()["spawn_count"]
                )
                if status == "requeue":
                    max_retries = int(settings.config.get("queue_max_rate_retries", 20))
                    if spawn_count >= max_retries:
                        status = "failed"
                        outcome = {
                            "status": "failed",
                            "error_code": "E_RATE",
                            "error_message": "限频/并发重试超过上限（%d 次）" % max_retries,
                        }
                    else:
                        delay = float(settings.config.get("requeue_delay_s", 15.0))
                        not_before = (now_dt() + timedelta(seconds=delay)).isoformat(timespec="microseconds")
                        conn.execute(
                            "UPDATE generation_items SET status='queued', not_before=?, error_code=NULL, "
                            "error_message=NULL, started_at=NULL, finished_at=NULL WHERE id=?",
                            (not_before, iid),
                        )
                        compute_generation_status(conn, gid, settings=settings, source="queue_requeue")
                        audit_event(
                            conn,
                            "generation_item",
                            iid,
                            "generation.item_requeued",
                            {"generation_id": gid, "item_id": iid, "exit_code": outcome.get("exit_code")},
                        )
                        return
                # 终态
                fields = {
                    "status": status,
                    "provider": outcome.get("provider"),
                    "model": outcome.get("model"),
                    "call_id": outcome.get("call_id"),
                    "route_fallback": int(outcome.get("route_fallback") or 0),
                    "cached": int(outcome.get("cached") or 0),
                    "size": outcome.get("size"),
                    "cost_cny": float(outcome.get("cost_cny") or 0),
                    "output_rel_path": outcome.get("output_rel_path"),
                    "sha256": outcome.get("sha256"),
                    "bytes": outcome.get("bytes"),
                    "width": outcome.get("width"),
                    "height": outcome.get("height"),
                    "mime": outcome.get("mime"),
                    "error_code": outcome.get("error_code"),
                    "error_message": truncate(outcome.get("error_message"), 500) if outcome.get("error_message") else None,
                    "not_before": None,
                    "finished_at": ts,
                }
                sets = ", ".join("%s=?" % k for k in fields)
                try:
                    conn.execute(
                        "UPDATE generation_items SET %s WHERE id=?" % sets, list(fields.values()) + [iid]
                    )
                except Exception as exc:  # noqa: BLE001 — call_id 唯一冲突兜底
                    if "call_id" in str(exc).lower() or "unique" in str(exc).lower():
                        fields["call_id"] = None
                        sets = ", ".join("%s=?" % k for k in fields)
                        conn.execute(
                            "UPDATE generation_items SET %s WHERE id=?" % sets, list(fields.values()) + [iid]
                        )
                    else:
                        raise
                compute_generation_status(conn, gid, settings=settings, source="queue")
                audit_event(
                    conn,
                    "generation_item",
                    iid,
                    "generation.item_done",
                    {
                        "generation_id": gid,
                        "item_id": iid,
                        "status": status,
                        "exit_code": outcome.get("exit_code"),
                        "cost_cny": fields["cost_cny"],
                        "call_id": fields["call_id"],
                    },
                )
        finally:
            conn.close()
