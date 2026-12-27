"""`/api/v1/agents`：Agent 管理（AI Agent 中心 › Agent 管理）。

權限碼：讀取 `agents.read`（Auditor 唯讀）；`PATCH`、`enable`、`disable` 需 `agents.manage`。
ADR-0005：沒有 `POST /agents`，prompt 與工具在程式碼裡，這裡只能改執行設定與啟停。
未實作的 Agent 啟用或調整回 409；平台邏輯的 Agent（`platform_logic`）調整執行設定回 409
`AGENT_PLATFORM_LOGIC`；模型不在 Anthropic 允許清單回 422；變更寫稽核（含前後值）。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.schemas.ai import AgentItem, AgentUpdate
from app.schemas.common import ErrorResponse, SuccessResponse
from app.services.agent_admin import AgentAdminService, allowed_models
from app.services.audit import AuditRecorder, get_audit_recorder

router = APIRouter(prefix="/agents", tags=["agents"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
AgentReader = Annotated[CurrentUser, Depends(require_permissions("agents.read"))]
AgentManager = Annotated[CurrentUser, Depends(require_permissions("agents.manage"))]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _service(session: SessionDep, audit: AuditDep) -> AgentAdminService:
    return AgentAdminService(session, audit)


ServiceDep = Annotated[AgentAdminService, Depends(_service)]


@router.get("", response_model=SuccessResponse[list[AgentItem]], responses=_errors(401, 403))
async def list_agents(
    service: ServiceDep, current: AgentReader
) -> SuccessResponse[list[AgentItem]]:
    items = await service.list_agents()
    return SuccessResponse(
        data=items, meta={"total": len(items), "allowed_models": allowed_models()}
    )


@router.patch(
    "/{agent_id}",
    response_model=SuccessResponse[AgentItem],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_agent(
    agent_id: uuid.UUID, payload: AgentUpdate, service: ServiceDep, current: AgentManager
) -> SuccessResponse[AgentItem]:
    return SuccessResponse(data=await service.update(agent_id, payload))


@router.post(
    "/{agent_id}/enable",
    response_model=SuccessResponse[AgentItem],
    responses=_errors(401, 403, 404, 409),
)
async def enable_agent(
    agent_id: uuid.UUID, service: ServiceDep, current: AgentManager
) -> SuccessResponse[AgentItem]:
    return SuccessResponse(data=await service.set_status(agent_id, True))


@router.post(
    "/{agent_id}/disable",
    response_model=SuccessResponse[AgentItem],
    responses=_errors(401, 403, 404),
)
async def disable_agent(
    agent_id: uuid.UUID, service: ServiceDep, current: AgentManager
) -> SuccessResponse[AgentItem]:
    return SuccessResponse(data=await service.set_status(agent_id, False))
