"""测试用本地 mock HTTP 服务器（仅 127.0.0.1，零外网）。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _handle(self) -> None:
        mock: MockHTTPServer = self.server.mock  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        req = {
            "method": self.command,
            "path": self.path,
            "path_only": self.path.split("?", 1)[0],
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body,
        }
        mock.requests.append(req)
        handler = mock.routes.get(req["path_only"]) or mock.fallback
        status, headers, resp_body = handler(req)
        headers = dict(headers or {})
        if isinstance(resp_body, (dict, list)):
            resp_body = json.dumps(resp_body, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json; charset=utf-8")
        elif isinstance(resp_body, str):
            resp_body = resp_body.encode("utf-8")
        elif resp_body is None:
            resp_body = b""
        try:
            self.send_response(int(status))
            for k, v in headers.items():
                self.send_header(k, str(v))
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(resp_body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_HEAD = _handle
    do_DELETE = _handle

    def log_message(self, fmt, *args):  # noqa: A003
        return


class MockHTTPServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.routes: dict[str, Callable[[dict], tuple[int, dict, Any]]] = {}
        self.fallback: Callable[[dict], tuple[int, dict, Any]] = lambda req: (
            404,
            {},
            {"error": "mock: no route for %s" % req["path_only"]},
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.mock = self  # type: ignore[attr-defined]
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d" % self.port
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def route(self, path: str, handler: Any) -> None:
        if callable(handler):
            self.routes[path] = handler
        else:
            resp = handler
            if isinstance(resp, tuple):
                self.routes[path] = lambda req, r=resp: r
            else:
                self.routes[path] = lambda req, r=resp: (200, {}, r)

    def clear(self) -> None:
        self.requests.clear()
        self.routes.clear()
        self.fallback = lambda req: (404, {}, {"error": "mock: no route for %s" % req["path_only"]})

    def close(self) -> None:
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
