"""`/api/v1/me/*`：目前使用者自己的跨應用資料（#84：我的待簽；P5-e1 #139 依環境分開）。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.schemas.common import ErrorResponse, SuccessResponse
from app.schemas.inbox import MeInbox
from app.services.runtime_inbox import my_inbox

router = APIRouter(prefix="/me", tags=["me"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}


@router.get("/inbox", response_model=SuccessResponse[MeInbox], responses=_ERRORS)
async def get_my_inbox(
    request: Request,
    current: CurrentUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    environment: Literal["test", "production"] | None = None,
) -> SuccessResponse[MeInbox]:
    """某個環境所有應用等我處理的簽核：各應用的待簽數與清單（舊到新）。資料經 runtime 內部介面取得。

    `environment` 沒帶時：有任何已發布的應用就是正式環境，否則測試環境（回應的 `environment`）。
    """
    data = await my_inbox(request, session, current.user.id, limit=limit, environment=environment)
    return SuccessResponse(data=data)
