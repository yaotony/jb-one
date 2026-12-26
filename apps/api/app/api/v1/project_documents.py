"""規格文件確認與 AI 專案上下文（P2-d，#28）。

| 端點 | 權限 |
|---|---|
| `POST /specifications/{id}/confirm` | 專案 Owner 或具 `projects.manage` 的管理者（成員 403）＊ |
| `GET /projects/{id}/context` | `conversations.read`＋看得到該專案 |
| `POST /projects/{id}/context/refresh` | `conversations.write`＋可寫入專案內容（成員或管理者） |

- 同專案同 document_type 只能有一份 `confirmed`：確認新版時原本已確認的那份改成 `superseded`
  （partial unique index 再保證一次）。Phase 3 只讀已確認版。
- ＊服務合約（`service_contract`，#52）：專案 owner 成員，或具 `contracts.confirm` 且可寫入該專案的
  管理者才能確認（其他人 403）；確認時若架構設計子任務正在等它，任務離開 `waiting_user`
  （`app.services.contract_confirmation`），稽核 `contract.confirm`。
- 確認時在同一個交易寫 outbox 事件 `specification.confirmed`（#69，見 `app/services/events.py`）。
- 重新整理摘要在請求內直接經 AI Gateway 呼叫模型（agent_code A02），用各類型已確認（否則最新）
  文件與專案最近的訊息；確認文件與重新整理摘要都寫稽核。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.models import Agent, AgentTask, Project, Specification, TaskEvent
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.tasks import ProjectContextData, SpecificationData
from app.services import agent_tasks as tasks
from app.services import contract_confirmation as contracts
from app.services import events as platform_events
from app.services import project_context as contexts
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.conversation_access import ensure_writable, not_found, visible_project
from app.services.project_scope import ARCHIVED, build_scope, membership_roles, visible_projects
from app.services.task_events import publish_events
from jb_one_agents.agents.context import build_summary_request, clean_summary
from jb_one_agents.agents.requirement import REQUIREMENT_AGENT_CODE
from jb_one_llm import AIGateway, GatewayError, RequestMetadata

router = APIRouter(tags=["ai-tasks"])

ReadUser = Annotated[CurrentUser, Depends(require_permissions("conversations.read"))]
WriteUser = Annotated[CurrentUser, Depends(require_permissions("conversations.write"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

_CONFIRM_FORBIDDEN = "只有專案 Owner 或管理者可以確認文件"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


# ---- 確認文件 ----


@router.post(
    "/specifications/{specification_id}/confirm",
    response_model=SuccessResponse[SpecificationData],
    responses=_errors(401, 403, 404, 409),
)
async def confirm_specification(
    request: Request,
    specification_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[SpecificationData]:
    """把這一版標成已確認；同專案同類型原本已確認的那份改成 superseded。重複確認不變。

    服務合約另外讓等待確認的任務離開 `waiting_user`（見模組說明）。
    """
    scope = await build_scope(session, current)
    spec = await session.scalar(
        select(Specification)
        .where(
            Specification.id == specification_id,
            Specification.project_id.in_(visible_projects(scope).with_only_columns(Project.id)),
        )
        .with_for_update()
    )
    if spec is None:
        raise not_found("找不到這份文件")
    project = await session.get(Project, spec.project_id)
    assert project is not None  # noqa: S101 - FK 保證存在
    role = (await membership_roles(session, scope.user_id, [project.id])).get(project.id)
    contract = contracts.is_contract(spec)
    if contract:
        if not contracts.can_confirm_contract(current, scope, project, role):
            raise AppError(403, ErrorCode.FORBIDDEN, contracts.CONTRACT_FORBIDDEN)
    elif not scope.can_write(project, role):
        raise AppError(403, ErrorCode.FORBIDDEN, _CONFIRM_FORBIDDEN)
    if project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能確認文件")
    if spec.status == "confirmed":
        return SuccessResponse(data=tasks.specification_data(spec))

    previous = list(
        await session.scalars(
            select(Specification)
            .where(
                Specification.project_id == spec.project_id,
                Specification.document_type == spec.document_type,
                Specification.status == "confirmed",
                Specification.id != spec.id,
            )
            .with_for_update()
        )
    )
    for old in previous:
        old.status = "superseded"
    await session.flush()
    parent: AgentTask | None = None
    events: list[TaskEvent] = []
    if contract:
        # 先檢查任務狀態（等的是別版或正在重產時 409），再改文件
        parent, events = await contracts.advance_task(session, spec, current)
    spec.status = "confirmed"
    spec.confirmed_at = tasks.now()
    spec.confirmed_by = current.user.id
    await session.flush()
    await session.refresh(spec)
    data = tasks.specification_data(spec)
    # 事件與確認在同一個交易（#69）：commit 失敗兩者都不存在；n8n 停機不影響確認
    await platform_events.emit_specification_confirmed(
        session, spec, actor_user_id=current.user.id, superseded_ids=[old.id for old in previous]
    )
    await session.commit()
    await publish_events(request.app.state.redis.client, events)
    if parent is not None:
        # 合約確認後交給 worker 執行程式碼階段（#53）；佇列不可用時任務標 failed
        await contracts.dispatch_code_stages(request, session, parent.id)
    if contract:
        await audit.record(
            "contract.confirm",
            "specification",
            spec.id,
            {
                "project_id": spec.project_id,
                "conversation_id": spec.conversation_id,
                "version": spec.version,
                "services": len((spec.structured or {}).get("services") or []),
                "task_id": None if parent is None else parent.id,
                "superseded": [old.id for old in previous],
            },
        )
        return SuccessResponse(data=data)
    await audit.record(
        "specification.confirm",
        "specification",
        spec.id,
        {
            "project_id": spec.project_id,
            "conversation_id": spec.conversation_id,
            "document_type": spec.document_type,
            "version": spec.version,
            "superseded": [old.id for old in previous],
        },
    )
    return SuccessResponse(data=data)


# ---- 專案上下文 ----


async def _context_data(
    session: AsyncSession, settings: Settings, project_id: uuid.UUID
) -> ProjectContextData:
    record = await contexts.get_project_context(session, project_id)
    documents = await contexts.context_specifications(session, project_id)
    return ProjectContextData(
        project_id=project_id,
        summary=record.summary if record is not None else "",
        token_estimate=record.token_estimate if record is not None else 0,
        source_task_id=record.source_task_id if record is not None else None,
        updated_at=record.updated_at if record is not None else None,
        max_tokens=settings.ai_context_max_tokens,
        max_messages=settings.ai_context_max_messages,
        summary_max_tokens=settings.ai_context_summary_max_tokens,
        documents=[tasks.specification_item(d) for d in documents],
    )


@router.get(
    "/projects/{project_id}/context",
    response_model=SuccessResponse[ProjectContextData],
    responses=_errors(401, 403, 404),
)
async def get_context(
    request: Request, project_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[ProjectContextData]:
    """AI 記得的專案摘要，與組裝上下文時會帶入的文件（各類型已確認版，沒有就最新版）。"""
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, project_id)
    return SuccessResponse(data=await _context_data(session, _settings(request), project.id))


@router.post(
    "/projects/{project_id}/context/refresh",
    response_model=SuccessResponse[ProjectContextData],
    responses=_errors(401, 403, 404, 409, 503),
)
async def refresh_context(
    request: Request,
    project_id: uuid.UUID,
    current: WriteUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ProjectContextData]:
    """重新產生專案摘要（經 AI Gateway 呼叫模型；遮罩、預算、`llm_calls` 照常）。"""
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, project_id)
    await ensure_writable(session, scope, project)
    settings = _settings(request)
    limits = contexts.context_limits(settings)
    record = await contexts.get_project_context(session, project.id)
    documents = await contexts.context_specifications(session, project.id)
    messages = await contexts.recent_project_messages(session, project.id, limits.max_messages)
    agent = await session.scalar(select(Agent).where(Agent.code == REQUIREMENT_AGENT_CODE))
    base = build_summary_request(
        current_summary=record.summary if record is not None else None,
        documents=[contexts.to_context_document(d) for d in documents],
        messages=messages,
        limits=limits,
        note="使用者要求重新整理專案摘要，請依目前的文件與對話重寫一份完整的摘要。",
    )
    gateway: AIGateway = request.app.state.ai_gateway
    try:
        response = await gateway.complete(
            base.model_copy(
                update={
                    "model": agent.model_name if agent is not None else None,
                    "metadata": RequestMetadata(
                        agent_code=REQUIREMENT_AGENT_CODE,
                        project_id=project.id,
                        user_id=current.user.id,
                    ),
                }
            )
        )
    except GatewayError as exc:
        raise AppError(
            503, ErrorCode.SERVICE_UNAVAILABLE, f"重新整理摘要失敗：{exc.message}"
        ) from None
    summary, tokens = clean_summary(response.text, limits)
    if not summary:
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, "模型沒有回覆摘要內容，請稍後再試")
    await contexts.save_summary(
        session, project.id, summary, tokens, source_task_id=None, updated_by=current.user.id
    )
    await session.commit()
    await audit.record(
        "project_context.refresh",
        "project_context",
        project.id,
        {"project_id": project.id, "token_estimate": tokens, "call_id": response.call_id},
    )
    project_id = project.id
    session.expire_all()
    return SuccessResponse(data=await _context_data(session, settings, project_id))
