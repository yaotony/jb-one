"""`GET /api/v1/ops/overview`：系統監控頁的彙總（維運中心，#48）。需 `ops.overview.read`。

服務健康、最近 24 小時 5xx 比例與 P95、佇列長度、AI Gateway 狀態、磁碟、最近一次備份、未關閉的
異常數。Prometheus／Alertmanager 查不到時對應欄位為空值，`prometheus.available=false`，其餘照常
回傳（見 `app/services/ops_overview.py`）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.schemas.common import ErrorResponse, SuccessResponse
from app.schemas.incidents import OpsOverview
from app.services.ops_overview import build_overview

router = APIRouter(tags=["ops-overview"])

OverviewUser = Annotated[CurrentUser, Depends(require_permissions("ops.overview.read"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get(
    "/ops/overview",
    response_model=SuccessResponse[OpsOverview],
    responses={code: {"model": ErrorResponse} for code in (401, 403)},
)
async def ops_overview(
    request: Request, _: OverviewUser, session: SessionDep
) -> SuccessResponse[OpsOverview]:
    app = request.app
    overview = await build_overview(app, session, app.state.ops_clients, app.state.ops_config)
    return SuccessResponse(data=overview)
