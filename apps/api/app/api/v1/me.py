"""`/api/v1/me/*`：目前使用者自己的跨應用資料（#84：我的待簽）。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request

from app.api.deps import CurrentUserDep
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
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> SuccessResponse[MeInbox]:
    """所有應用等我處理的簽核：各應用的待簽數與清單（舊到新）。資料經 runtime 內部介面取得。"""
    return SuccessResponse(data=await my_inbox(request, current.user.id, limit=limit))
