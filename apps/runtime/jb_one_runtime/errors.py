"""統一錯誤處理：所有錯誤都轉成 {success: false, error: {code, message, details}}。

格式與 api 完全相同。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from jb_one_runtime.logging import get_logger
from jb_one_runtime.responses import error_response

logger = get_logger(__name__)


class ErrorCode:
    """錯誤代碼常數；與 api 的 `ErrorCode` 同名同值，前端依這些字串判斷。"""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    HTTP_ERROR = "HTTP_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    DSL_INVALID = "DSL_INVALID"
    APP_ACCESS_DENIED = "APP_ACCESS_DENIED"
    APP_NOT_FOUND = "APP_NOT_FOUND"
    APP_NOT_DEPLOYED = "APP_NOT_DEPLOYED"
    RECORD_NOT_EDITABLE = "RECORD_NOT_EDITABLE"
    INVALID_TRANSITION = "INVALID_TRANSITION"
    APPROVER_UNRESOLVED = "APPROVER_UNRESOLVED"
    APPROVER_INACTIVE = "APPROVER_INACTIVE"
    # API 金鑰超過速率限制（P6-d2 #67）
    RATE_LIMITED = "RATE_LIMITED"
    # 報表（P6-e #66）：查詢超過 statement_timeout（504）、匯出檔超過大小上限（413）
    REPORT_TIMEOUT = "REPORT_TIMEOUT"
    REPORT_TOO_LARGE = "REPORT_TOO_LARGE"
    # QA 執行環境（P5-b1 #75）：execute 之前沒有 prepare，或登記已過期、已 teardown
    QA_NOT_PREPARED = "QA_NOT_PREPARED"


_HTTP_ERROR_CODES: dict[int, str] = {
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    429: ErrorCode.RATE_LIMITED,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}


class RuntimeAppError(Exception):
    """業務錯誤：由 handler 轉成統一錯誤格式。訊息會直接回給呼叫端，不可含敏感值。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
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
    assert isinstance(exc, RuntimeAppError)  # noqa: S101 - 由 FastAPI 依型別分派
    return error_response(exc.status_code, exc.code, exc.message, exc.details, exc.headers)


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101 - 由 FastAPI 依型別分派
    # 不回傳 input 欄位，避免把呼叫端送來的敏感值原樣反射回去。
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
    app.add_exception_handler(RuntimeAppError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
