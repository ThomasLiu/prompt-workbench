"""测试用本地 fake 服务商 HTTP 端点（挂到 tests/mock_http.MockHTTPServer 上）。

- GET /models：校验 Authorization: Bearer <key>，无效 → 401 JSON；返回 data[].id（可带元数据单价）。
- POST /images/generations（及 /image_generation）：返回 PNG b64_json（MiniMax 返回 data.image_base64[]）。
- 支持 fail_models（按 model 名返回 400）、slow（sleep 触发客户端超时）、401 模式。
"""

from __future__ import annotations

import base64
import json
import threading
from typing import Any

from testutil import make_png

TEST_API_KEY = "sk-wb472-SENTINEL-9f3c2a7e"


class ProviderController:
    def __init__(self, server):
        self.server = server
        self.calls: list[dict[str, Any]] = []
        self.models_calls: int = 0
        self.api_key = TEST_API_KEY
        self.fail_models: set[str] = set()
        self.slow_models: set[str] = set()
        self.slow_s = 1.5
        self.png = make_png(12, 12)
        self.auth_mode = "ok"  # ok | reject
        self.lock = threading.Lock()


def setup_provider_server(
    server,
    *,
    api_key: str = TEST_API_KEY,
    models: list[dict[str, Any]] | None = None,
    fail_models: list[str] | None = None,
    slow_models: list[str] | None = None,
    slow_s: float = 1.5,
    auth_ok: bool = True,
) -> ProviderController:
    ctrl = ProviderController(server)
    ctrl.api_key = api_key
    ctrl.fail_models = set(fail_models or [])
    ctrl.slow_models = set(slow_models or [])
    ctrl.slow_s = slow_s
    if models is None:
        models = [{"id": "doubao-seedream-5-5-261028"}]

    def _auth_ok(req: dict) -> bool:
        if not auth_ok:
            return False
        h = req["headers"].get("authorization", "")
        return h == "Bearer %s" % api_key

    def _models(req: dict):
        ctrl.models_calls += 1
        if not _auth_ok(req):
            return 401, {}, {"error": {"message": "invalid api key", "type": "auth_error"}}
        return 200, {}, {"object": "list", "data": models}

    def _generate(req: dict, *, minimax: bool):
        if not _auth_ok(req):
            return 401, {}, {"error": {"message": "invalid api key"}}
        try:
            body = json.loads(req["body"].decode("utf-8") or "{}")
        except Exception:
            body = {}
        with ctrl.lock:
            ctrl.calls.append(body)
        model = str(body.get("model") or "")
        if model in ctrl.fail_models:
            return 400, {}, {"error": {"message": "model rejected: %s" % model}}
        if model in ctrl.slow_models:
            import time as _time

            _time.sleep(ctrl.slow_s)
        b64 = base64.b64encode(ctrl.png).decode("ascii")
        if minimax:
            return 200, {}, {"data": {"image_base64": [b64]}}
        return 200, {}, {"data": [{"b64_json": b64}]}

    server.route("/models", _models)
    server.route("/images/generations", lambda req: _generate(req, minimax=False))
    server.route("/image_generation", lambda req: _generate(req, minimax=True))
    return ctrl
