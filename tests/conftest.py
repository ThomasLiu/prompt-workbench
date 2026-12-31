"""pytest 共享夹具：隔离 WB_HOME、fake imagegen、禁外网守卫、mock HTTP、app client。"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mock_http import MockHTTPServer  # noqa: E402
import httpx._utils as _httpx_utils  # noqa: E402

FAKE_SCRIPT = HERE / "fake_imagegen.py"

TEST_DEFAULT_CONFIG: dict[str, Any] = {
    "throttle_min_interval_s": 0.0,
    "requeue_delay_s": 0.03,
    "queue_poll_interval_s": 0.02,
    "paid_status_ttl_s": 30.0,
    "imagegen_timeout_s": 15.0,
    "imagegen_path": str(FAKE_SCRIPT),
    "paid_guard_path": str(FAKE_SCRIPT),
    "disable_keychain": True,
    # item 472 通用工作台：测试统一走 MockDelivery / 短超时
    "assistant_delivery_backend": "mock",
    "assistant_delivery_timeout_s": 0.3,
    "assistant_delivery_mock_result": "ok",
    "assistant_delivery_mock_auto_reply": False,
    "provider_http_timeout_s": 1.0,
    "overlay_max_bytes": 10 * 1024 * 1024,
}

_CLEAR_ENV = (
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "DASHSCOPE_API_KEY",
    "OPENAI_API_KEY",
    "WB_ALLOW_ENV_KEYS",
    "OPC_PAID_KILL",
    "OPC_PAID_DRY_RUN",
    "OPC_PAID_BOT",
)


def deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


@pytest.fixture(autouse=True)
def no_external_network(monkeypatch):
    """禁止任何非回环网络连接/DNS（允许 127.0.0.1/::1/localhost 与 unix socket）。

    同时清代理环境变量并屏蔽 urllib/httpx 的 getproxies（防止系统代理 127.0.0.1:xxxx 绕过 socket 守卫）。
    """
    for k in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    monkeypatch.setattr(_httpx_utils, "getproxies", lambda: {})
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    loopback = {"127.0.0.1", "::1", "localhost", ""}

    def _check(sock, address):
        if getattr(sock, "family", None) == getattr(socket, "AF_UNIX", -1):
            return
        if isinstance(address, tuple) and address and str(address[0]) in loopback:
            return
        raise RuntimeError("外部网络访问被测试守卫禁止: %r" % (address,))

    def connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(self, address)
        return real_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        h = host.decode() if isinstance(host, bytes) else host
        if h is None or str(h) in loopback:
            return real_getaddrinfo(host, *args, **kwargs)
        raise RuntimeError("外部 DNS 查询被测试守卫禁止: %r" % (host,))

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


class FakeController:
    def __init__(self, directory: Path):
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)

    @property
    def behavior_path(self) -> Path:
        return self.dir / "behavior.json"

    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    @property
    def calls_path(self) -> Path:
        return self.dir / "calls.jsonl"

    def _read(self) -> dict:
        try:
            return json.loads(self.behavior_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _write(self, data: dict) -> None:
        self.behavior_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def set_behavior(self, **kwargs: Any) -> None:
        self._write(deep_merge(self._read(), kwargs))

    def set_raw(self, data: dict) -> None:
        self._write(data)

    def reset(self) -> None:
        self._write({})
        for p in (self.state_path, self.calls_path):
            try:
                p.unlink()
            except OSError:
                pass

    def calls(self) -> list[dict]:
        if not self.calls_path.exists():
            return []
        out = []
        for line in self.calls_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                pass
        return out

    def count(self, kind: str | None = None) -> int:
        calls = self.calls()
        if kind is None:
            return len(calls)
        return len([c for c in calls if c.get("kind") == kind or c.get("sub") == kind])


class WBClient(TestClient):
    auto_header = True

    def request(self, method, url, **kwargs):  # type: ignore[override]
        if self.auto_header and method.upper() not in ("GET", "HEAD", "OPTIONS"):
            headers = dict(kwargs.pop("headers", None) or {})
            if not any(k.lower() == "x-wb-request" for k in headers):
                headers["X-WB-Request"] = "1"
            kwargs["headers"] = headers
        return super().request(method, url, **kwargs)


class WBEnv:
    def __init__(self, home: Path, fake: FakeController, tmp: Path):
        self.home = home
        self.fake = fake
        self.tmp = tmp
        self.config_path = home / "config.json"

    def config(self, patch: dict | None = None) -> dict:
        return deep_merge(TEST_DEFAULT_CONFIG, patch or {})

    @contextmanager
    def client(
        self,
        *,
        start_worker: bool = True,
        config_patch: dict | None = None,
        token: str = "",
        allowed_hosts: list[str] | None = None,
        write_config: bool = False,
        bind_host: str = "127.0.0.1",
        bind_port: int = 8765,
    ):
        from workbench.api.app import create_app
        from workbench.config import Settings

        patch = self.config(config_patch)
        if write_config:
            self.config_path.write_text(json.dumps(patch, ensure_ascii=False), encoding="utf-8")
        settings = Settings.load(overrides=patch)
        app = create_app(
            settings,
            start_worker=start_worker,
            bind_host=bind_host,
            bind_port=bind_port,
            token=token,
            allowed_hosts=allowed_hosts,
        )
        with WBClient(app, base_url="http://127.0.0.1:8765") as c:
            yield c


@pytest.fixture
def fake_dir(tmp_path, monkeypatch) -> FakeController:
    d = tmp_path / "fake-imagegen"
    d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FAKE_DIR", str(d))
    ctrl = FakeController(d)
    ctrl.reset()
    return ctrl


@pytest.fixture
def mock_http():
    server = MockHTTPServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def wb(tmp_path, monkeypatch, fake_dir) -> WBEnv:
    home = tmp_path / "wbhome"
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
    monkeypatch.setenv("WB_HOME", str(home))
    monkeypatch.setenv("WB_DISABLE_KEYCHAIN", "1")
    for k in _CLEAR_ENV:
        monkeypatch.delenv(k, raising=False)
    env = WBEnv(home, fake_dir, tmp_path)
    env.config_path.write_text(json.dumps(env.config(), ensure_ascii=False), encoding="utf-8")
    return env


@pytest.fixture
def client(wb: WBEnv):
    with wb.client() as c:
        yield c


def wait_for_generation(client: WBClient, gid: int, timeout: float = 8.0, done_statuses=None) -> dict:
    done_statuses = set(done_statuses or ("succeeded", "partial", "failed", "canceled", "blocked"))

    def _poll():
        r = client.get("/api/generations/%d" % gid)
        if r.status_code != 200:
            return None
        data = r.json()
        if data.get("status") in done_statuses:
            return data
        return None

    from testutil import wait_until

    return wait_until(_poll, timeout=timeout, desc="generation %d 终态" % gid)


def wait_for_run(client: WBClient, run_id: int, timeout: float = 8.0) -> dict:
    def _poll():
        r = client.get("/api/img2prompt/%d" % run_id)
        if r.status_code != 200:
            return None
        data = r.json()
        if data.get("status") in ("succeeded", "failed"):
            return data
        return None

    from testutil import wait_until

    return wait_until(_poll, timeout=timeout, desc="img2prompt run %d 终态" % run_id)
