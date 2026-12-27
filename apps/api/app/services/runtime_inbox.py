"""經 runtime 內部介面取得「我的待簽」（#84）。

api 本身不連應用 schema（ADR-0011、#82 的隔離）：跨應用的待簽數與清單一律呼叫
`GET /runtime/internal/users/{user_id}/inbox?environment=`，帶 `RUNTIME_INTERNAL_SECRET`。

環境（P5-e1 #139）：
- 待簽依環境分開。沒指定時（`/me/inbox` 不帶 `environment`、平台 Dashboard 的
  `approvals_waiting_me`）：有任何已發布的應用就看正式環境，否則看測試環境（維持 P5 之前的行為）。
- 「我的應用」數（`my_apps_count`）：**已發布**而且我在正式環境有角色的應用，加上**已部署到測試
  環境、我是 Project 成員**而且在測試環境有角色的應用（同一個應用只算一次）。
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

import httpx
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Application, ProjectMember
from app.schemas.common import ErrorCode
from app.schemas.inbox import MeInbox

logger = get_logger(__name__)

# Dashboard 只要數字：runtime 慢或掛掉時不能拖住整個 Dashboard
DASHBOARD_TIMEOUT_SECONDS = 3.0
_UNAVAILABLE = "暫時無法取得待簽資料，請稍後再試"

InboxEnvironment = Literal["test", "production"]


class RuntimeInboxError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def fetch_inbox(
    request: Request,
    user_id: uuid.UUID,
    *,
    limit: int,
    environment: InboxEnvironment = "test",
    request_timeout: float | None = None,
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
                params={"limit": limit, "environment": environment},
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


async def default_environment(session: AsyncSession) -> InboxEnvironment:
    """有任何已發布的應用就是正式環境，否則測試環境。"""
    published = await session.scalar(
        select(Application.id).where(Application.current_version_id.is_not(None)).limit(1)
    )
    return "production" if published is not None else "test"


async def my_apps_count(
    request: Request,
    session: AsyncSession,
    user_id: uuid.UUID,
    primary: MeInbox,
    *,
    request_timeout: float | None = None,
) -> int:
    """「我的應用」數；`primary` 是已經取得的某一個環境的彙總，另一個環境需要時再查。"""
    production: MeInbox | None = primary if primary.environment == "production" else None
    test: MeInbox | None = primary if primary.environment == "test" else None
    if production is None and await default_environment(session) == "production":
        production = await fetch_inbox(
            request, user_id, limit=0, environment="production", request_timeout=request_timeout
        )
    if test is None:
        test = await fetch_inbox(
            request, user_id, limit=0, environment="test", request_timeout=request_timeout
        )
    member_codes = set(
        await session.scalars(
            select(Application.code)
            .join(ProjectMember, ProjectMember.project_id == Application.project_id)
            .where(ProjectMember.user_id == user_id)
        )
    )
    codes = {app.code for app in production.apps if app.has_access} if production else set()
    codes |= {app.code for app in test.apps if app.has_access and app.code in member_codes}
    return len(codes)


async def my_inbox(
    request: Request,
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    limit: int,
    environment: InboxEnvironment | None = None,
) -> MeInbox:
    try:
        env = environment or await default_environment(session)
        data = await fetch_inbox(request, user_id, limit=limit, environment=env)
        data.my_apps_count = await my_apps_count(request, session, user_id, data)
        return data
    except RuntimeInboxError as exc:
        if exc.code == ErrorCode.RUNTIME_NOT_CONFIGURED:
            raise AppError(
                503, exc.code, "尚未設定 RUNTIME_INTERNAL_SECRET，無法取得待簽資料"
            ) from None
        raise AppError(503, exc.code, _UNAVAILABLE) from None
