"""统一 API 错误体：{"error": {"code", "message", "details"}}。"""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.details = details if details is not None else {}


def bad_request(message: str, code: str = "validation_error", details: Any = None) -> ApiError:
    return ApiError(400, code, message, details)


def not_found(message: str = "资源不存在", code: str = "not_found", details: Any = None) -> ApiError:
    return ApiError(404, code, message, details)


def conflict(code: str, message: str, details: Any = None) -> ApiError:
    return ApiError(409, code, message, details)


def unprocessable(code: str, message: str, details: Any = None) -> ApiError:
    return ApiError(422, code, message, details)


def payload(data: Any, status_code: int = 200):
    from fastapi.responses import JSONResponse

    return JSONResponse(content=data, status_code=status_code)
