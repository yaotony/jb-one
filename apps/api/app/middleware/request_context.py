"""Request ID 與存取日誌 middleware（純 ASGI，不用 BaseHTTPMiddleware）。

- 從 `X-Request-ID` 取得請求編號；沒有或格式不安全時產生 UUID。
- 編號放進 structlog contextvars（之後同一請求的日誌都帶 request_id）與回應 header。
- 請求結束寫一筆 JSON 存取日誌：方法、路徑、狀態碼、耗時；同時記 Prometheus HTTP 指標
  （路徑樣板、狀態碼、延遲直方圖，#45）。
- 下游丟出未處理例外時，在這裡轉成 INTERNAL_ERROR 500（不含 stack trace），
  讓 500 回應同樣帶 `X-Request-ID`。
"""

from __future__ import annotations

import re
import time
import uuid

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import get_logger
from app.core.metrics import observe_http_request, route_template
from app.core.responses import error_response
from app.schemas.common import ErrorCode

REQUEST_ID_HEADER = "X-Request-ID"
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

logger = get_logger("app.access")


def _resolve_request_id(scope: Scope) -> str:
    for name, value in scope.get("headers", []):
        if name.lower() == b"x-request-id":
            candidate = bytes(value).decode("latin-1").strip()
            if _SAFE_REQUEST_ID.fullmatch(candidate):
                return candidate
            break
    return str(uuid.uuid4())


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _resolve_request_id(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        path = scope.get("path", "")
        method = scope.get("method", "")

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id, method=method, path=path)

        started = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            logger.exception("unhandled_exception")
            if response_started:
                raise
            status_code = 500
            response = error_response(
                500,
                ErrorCode.INTERNAL_ERROR,
                "伺服器發生未預期的錯誤",
                headers={REQUEST_ID_HEADER: request_id},
            )
            await response(scope, receive, send)
        finally:
            elapsed = time.perf_counter() - started
            duration_ms = round(elapsed * 1000, 2)
            logger.info("http_request", status_code=status_code, duration_ms=duration_ms)
            observe_http_request(method, route_template(scope), status_code, elapsed)
            structlog.contextvars.clear_contextvars()
