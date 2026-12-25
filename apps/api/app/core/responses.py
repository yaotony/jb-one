"""產生統一格式 JSON 回應的輔助函式。"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from app.schemas.common import ErrorBody, ErrorResponse


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=details or []))
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json"),
        headers=headers,
    )
