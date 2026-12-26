"""經 runtime 內部介面取得「我的待簽」（#84）。

api 本身不連應用 schema（ADR-0011、#82 的隔離）：跨應用的待簽數與清單一律呼叫
`GET /runtime/internal/users/{user_id}/inbox`，帶 `RUNTIME_INTERNAL_SECRET`。
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from fastapi import Request

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.schemas.common import ErrorCode
from app.schemas.inbox import MeInbox

logger = get_logger(__name__)

# Dashboard 只要數字：runtime 慢或掛掉時不能拖住整個 Dashboard
DASHBOARD_TIMEOUT_SECONDS = 3.0
_UNAVAILABLE = "暫時無法取得待簽資料，請稍後再試"


class RuntimeInboxError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def fetch_inbox(
    request: Request, user_id: uuid.UUID, *, limit: int, request_timeout: float | None = None
) -> MeInbox:
    """呼叫 runtime。

    失敗丟 `RuntimeInboxError`（`RUNTIME_NOT_CONFIGURED`／`RUNTIME_UNAVAILABLE`）。
    """
    settings: Settings = request.app.state.settings
    secret = settings.runtime_internal_secret_value
    if secret is None:
        raise RuntimeInboxError(ErrorCode.RUNTIME_NOT_CONFIGURED)
    headers = {"Authorization": f"Bearer {secret}"}
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        headers["X-Request-ID"] = str(request_id)
    try:
        async with httpx.AsyncClient(
            transport=request.app.state.runtime_transport,
            base_url=settings.runtime_internal_url,
            timeout=request_timeout or settings.runtime_request_timeout_seconds,
        ) as client:
            response = await client.get(
                f"/runtime/internal/users/{user_id}/inbox",
                params={"limit": limit},
                headers=headers,
            )
        if response.status_code == 200:
            data: dict[str, Any] = response.json()["data"]
            return MeInbox.model_validate(data)
        logger.warning("runtime_inbox_failed", status_code=response.status_code)
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        # 只記例外類別，不記 URL 或密鑰
        logger.warning("runtime_inbox_unreachable", error_type=type(exc).__name__)
    raise RuntimeInboxError(ErrorCode.RUNTIME_UNAVAILABLE)


async def my_inbox(request: Request, user_id: uuid.UUID, *, limit: int) -> MeInbox:
    try:
        return await fetch_inbox(request, user_id, limit=limit)
    except RuntimeInboxError as exc:
        if exc.code == ErrorCode.RUNTIME_NOT_CONFIGURED:
            raise AppError(
                503, exc.code, "尚未設定 RUNTIME_INTERNAL_SECRET，無法取得待簽資料"
            ) from None
        raise AppError(503, exc.code, _UNAVAILABLE) from None
