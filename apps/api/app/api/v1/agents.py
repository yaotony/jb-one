"""`/api/v1/agents`：Agent 列表（AI Agent 中心 › Agent 管理；調整設定的端點在 #30）。

權限碼：`agents.read`。ADR-0005：沒有 `POST /agents`，prompt 與工具在程式碼裡。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.models import Agent
from app.schemas.ai import AgentItem
from app.schemas.common import ErrorResponse, SuccessResponse

router = APIRouter(prefix="/agents", tags=["agents"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AgentReader = Annotated[CurrentUser, Depends(require_permissions("agents.read"))]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


@router.get("", response_model=SuccessResponse[list[AgentItem]], responses=_errors(401, 403))
async def list_agents(
    session: SessionDep, current: AgentReader
) -> SuccessResponse[list[AgentItem]]:
    rows = (await session.scalars(select(Agent).order_by(Agent.code))).all()
    items = [AgentItem.model_validate(row, from_attributes=True) for row in rows]
    return SuccessResponse(data=items, meta={"total": len(items)})
