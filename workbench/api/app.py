"""FastAPI app 工厂：中间件（Host/Origin/X-WB-Request/CSP/日志）、统一错误体、静态页、路由挂载。"""

from __future__ import annotations

import hmac
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import APP_VERSION
from ..config import Settings
from ..db import connect, migrate
from ..paid import PaidClient
from ..util import redact
from .errors import ApiError

CSP = "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'"
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def error_response(status_code: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "details": details if details is not None else {}}},
    )


def _build_allowed_hosts(settings: Settings, bind_host: str, bind_port: int, extra: list[str] | None) -> set[str]:
    hosts: set[str] = set()
    loopbacks = {"127.0.0.1", "localhost", "::1", "[::1]"}
    names = {bind_host}
    if bind_host in ("0.0.0.0", "::", "127.0.0.1", "localhost"):
        names |= loopbacks
    for h in names:
        hh = h
        hosts.add(f"{hh}:{bind_port}")
        if bind_port == 80:
            hosts.add(hh)
    hosts.discard("::1:%d" % bind_port)
    hosts.add("127.0.0.1:%d" % bind_port)
    hosts.add("localhost:%d" % bind_port)
    hosts.add("[::1]:%d" % bind_port)
    if bind_host not in ("0.0.0.0", "::", "127.0.0.1", "localhost"):
        hosts.add(f"{bind_host}:{bind_port}")
    for h in list(settings.config.get("extra_allowed_hosts") or []):
        hosts.add(str(h))
    for h in extra or []:
        hosts.add(str(h))
    return hosts


def create_app(
    settings: Settings | None = None,
    *,
    start_worker: bool = True,
    bind_host: str = "127.0.0.1",
    bind_port: int = 8765,
    token: str = "",
    allowed_hosts: list[str] | None = None,
) -> FastAPI:
    settings = settings or Settings.load()
    settings.ensure_dirs()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from ..secrets import validate_secret_store

        validate_secret_store(settings)
        migrate(settings)
        from ..services.generations import recover_running_generations
        from ..services.img2prompt import recover_running_runs

        conn = connect(settings)
        try:
            recover_running_generations(conn, settings=settings)
            recover_running_runs(conn)
        finally:
            conn.close()
        from ..queue import GenerationQueue

        queue = GenerationQueue(settings, app.state.paid)
        app.state.queue = queue
        if start_worker:
            await queue.start()
        settings.log(
            "startup wb_home=%s worker=%s" % (settings.home, "on" if start_worker else "off")
        )
        try:
            yield
        finally:
            await queue.stop()
            settings.log("shutdown")

    app = FastAPI(
        title="OPC 提示词工作台",
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.paid = PaidClient(settings)
    app.state.start_worker = start_worker
    app.state.token = token or ""
    app.state.allowed_hosts = _build_allowed_hosts(settings, bind_host, bind_port, allowed_hosts)
    app.state.wb_origin = "http://127.0.0.1:%d" % int(bind_port)
    # 非回环/通配绑定必须带 token（CLI 强制）：此时允许任意 Host（如局域网 IP），由 token 作为访问闸门
    app.state.allow_any_host_with_token = bool(token) and bind_host not in ("127.0.0.1", "localhost", "::1")

    def _token_eq(a: str | None, b: str) -> bool:
        if not a:
            return False
        try:
            return hmac.compare_digest(str(a), str(b))
        except Exception:
            return False

    def _secure(resp):
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp

    @app.middleware("http")
    async def guard(request: Request, call_next):
        started = time.monotonic()
        method = request.method.upper()
        # 1) Host 白名单（防 DNS rebinding）
        host = (request.headers.get("host") or "").strip().lower()
        if host not in {h.lower() for h in app.state.allowed_hosts} and not app.state.allow_any_host_with_token:
            resp = error_response(400, "invalid_host", "Host 不在允许列表", {"host": host})
            return _secure(resp)
        # 2) 可选 token 鉴权（--token / 非回环绑定必须）
        tok = app.state.token
        if tok:
            supplied = _token_eq(request.cookies.get("wb_session"), tok) or _token_eq(request.headers.get("x-wb-token"), tok)
            if not supplied:
                auth = request.headers.get("authorization") or ""
                if auth.lower().startswith("bearer "):
                    supplied = _token_eq(auth[7:].strip(), tok)
            if not supplied and method in ("GET", "HEAD") and _token_eq(request.query_params.get("token"), tok):
                resp = RedirectResponse(url=request.url.path, status_code=303)
                resp.set_cookie("wb_session", tok, httponly=True, samesite="strict")
                return _secure(resp)
            if not supplied:
                resp = error_response(401, "unauthorized", "需要访问令牌")
                return _secure(resp)
        # 3) Origin 同源校验（非 GET/HEAD/OPTIONS）
        if method in MUTATING:
            origin = request.headers.get("origin")
            if origin:
                parsed = urlparse(origin)
                o_host = (parsed.netloc or "").lower()
                # 本服务仅明文 HTTP（无内置 TLS）；Origin 只接受 http 同源
                if parsed.scheme != "http" or o_host != host:
                    resp = error_response(400, "invalid_origin", "Origin 必须同源", {"origin": origin})
                    return _secure(resp)
            # 4) 自定义头 CSRF 防线
            if request.headers.get("x-wb-request") != "1":
                resp = error_response(
                    400, "missing_wb_request_header", "缺少 X-WB-Request: 1 请求头", {}
                )
                return _secure(resp)
        try:
            resp = await call_next(request)
        except Exception as exc:  # noqa: BLE001 — 兜底统一错误体
            settings.log(
                "error %s %s: %s" % (method, request.url.path, redact(str(exc), settings.secrets.all_values(), 300)),
                level=40,
            )
            resp = error_response(500, "internal_error", "内部错误")
        ms = (time.monotonic() - started) * 1000.0
        settings.log("%s %s %d %.1fms" % (method, request.url.path, resp.status_code, ms))
        return _secure(resp)

    # ---- 统一异常处理 ----
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError):
        errs = []
        for e in exc.errors():
            errs.append(
                {
                    "loc": [str(x) for x in e.get("loc", [])],
                    "msg": str(e.get("msg", "")),
                    "type": str(e.get("type", "")),
                }
            )
        return error_response(422, "validation_error", "请求参数校验失败", {"errors": errs})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed", 400: "validation_error"}.get(exc.status_code, "http_error")
        return error_response(exc.status_code, code, str(exc.detail or ""), {})

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception):
        settings.log("unhandled error: %s" % redact(str(exc), settings.secrets.all_values(), 300), level=40)
        return error_response(500, "internal_error", "内部错误")

    # ---- 路由 ----
    from . import routes_system

    app.include_router(routes_system.router)
    for modname in (
        "routes_prompts",
        "routes_chat",
        "routes_img2prompt",
        "routes_models",
        "routes_generations",
        # item 472 通用工作台（顺序：/api/wb/images/batch 先于 /api/wb/images/{iid} 匹配）
        "routes_wb_projects",
        "routes_wb_settings",
        "routes_wb_chat",
        "routes_wb_generations",
        "routes_wb_images",
        "routes_wb_marks",
        "routes_wb_search",
        "routes_wb_usage",
        "routes_wb_providers",
    ):
        try:
            mod = __import__("workbench.api." + modname, fromlist=["router"])
        except ImportError:
            continue
        router = getattr(mod, "router", None)
        if router is not None:
            app.include_router(router)

    # ---- 静态前端 ----
    # 新 SPA 目录固定为 workbench/static/wb/（T3 交付）；旧深色 SPA 随 T3 下线删除。
    SPA_DIR = STATIC_DIR / "wb"
    SPA_FALLBACK_HTML = (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>提示词工作台</title></head><body><div id=\"app\">"
        "<p>提示词工作台</p></div></body></html>"
    )

    def _spa_response():
        index_file = SPA_DIR / "index.html"
        if index_file.is_file():
            resp = FileResponse(str(index_file), media_type="text/html; charset=utf-8")
        else:
            # 新前端资产由 T3 交付；未合入前返回最小占位页（不含任何旧页面元素）
            resp = HTMLResponse(SPA_FALLBACK_HTML)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return _spa_response()

    @app.get("/p/{project_id}", include_in_schema=False)
    def page_project(project_id: str):
        return _spa_response()

    @app.get("/p/{project_id}/f/{folder_id}", include_in_schema=False)
    def page_folder(project_id: str, folder_id: str):
        return _spa_response()

    @app.get("/p/{project_id}/f/{folder_id}/i/{image_id}", include_in_schema=False)
    def page_image(project_id: str, folder_id: str, image_id: str):
        return _spa_response()

    @app.get("/i/{image_id}", include_in_schema=False)
    def page_image_unfiled(image_id: str):
        return _spa_response()

    for _page_path in (
        "/compare",
        "/search",
        "/images",
        "/review",
        "/usage",
        "/settings/local",
        "/config/providers",
        "/config",
    ):
        app.add_api_route(
            _page_path,
            lambda: _spa_response(),
            methods=["GET"],
            include_in_schema=False,
        )

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        from fastapi.responses import Response

        return Response(status_code=204)

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    def spa_fallback(full_path: str, request: Request):
        # 未匹配的 /api/* 与 /static/* 一律 404（含已下线路由的任何方法）；其余未知 GET 路径回 SPA 首页
        if full_path.startswith("api/") or full_path.startswith("static/") or full_path == "favicon.ico":
            raise HTTPException(status_code=404, detail="Not Found")
        if request.method.upper() in ("GET", "HEAD"):
            return _spa_response()
        raise HTTPException(status_code=404, detail="Not Found")

    return app
