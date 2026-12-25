"""統一錯誤處理：所有錯誤都轉成 {success: false, error: {code, message, details}}。"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger
from app.core.responses import error_response
from app.schemas.common import ErrorCode
from jb_one_llm import CircuitOpenError, GatewayError

logger = get_logger(__name__)

_HTTP_ERROR_CODES: dict[int, str] = {
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    429: ErrorCode.RATE_LIMITED,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}


class AppError(Exception):
    """業務錯誤：由 handler 轉成統一錯誤格式。訊息會直接回給使用者，不可含敏感值。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: list[Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []
        self.headers = headers


async def _app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)  # noqa: S101 - 由 FastAPI 依型別分派
    return error_response(exc.status_code, exc.code, exc.message, exc.details, exc.headers)


async def _gateway_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """AI Gateway 的錯誤（預算、熔斷、逾時…）：code 與狀態碼由 Gateway 決定，訊息可直接給使用者。"""
    assert isinstance(exc, GatewayError)  # noqa: S101 - 由 FastAPI 依型別分派
    headers = {"Retry-After": str(exc.retry_after)} if isinstance(exc, CircuitOpenError) else None
    return error_response(exc.http_status, exc.code, exc.message, headers=headers)


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101 - 由 FastAPI 依型別分派
    # 不回傳 input 欄位，避免把使用者送來的敏感值原樣反射回去。
    details = [
        {
            "loc": list(error.get("loc", ())),
            "msg": error.get("msg", ""),
            "type": error.get("type", ""),
        }
        for error in exc.errors()
    ]
    return error_response(422, ErrorCode.VALIDATION_ERROR, "請求資料驗證失敗", details)


async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101 - 由 FastAPI 依型別分派
    status_code = exc.status_code
    code = _HTTP_ERROR_CODES.get(status_code, ErrorCode.HTTP_ERROR)
    if status_code == 404:
        message = "找不到請求的資源"
    elif isinstance(exc.detail, str) and exc.detail:
        message = exc.detail
    else:
        message = HTTPStatus(status_code).phrase
    headers = dict(exc.headers) if exc.headers else None
    return error_response(status_code, code, message, headers=headers)


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # 一般情況下 RequestContextMiddleware 已經先攔下；這裡是最後一道防線。
    logger.exception("unhandled_exception", path=request.url.path)
    return error_response(500, ErrorCode.INTERNAL_ERROR, "伺服器發生未預期的錯誤")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(GatewayError, _gateway_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
