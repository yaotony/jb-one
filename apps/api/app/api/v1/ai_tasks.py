"""AI 任務 API（P2-c，#27）：一句話需求 → Orchestrator 任務樹 → worker 執行；SSE 進度；規格文件。

| 端點 | 權限 |
|---|---|
| `POST /ai/generate` | `conversations.write`＋可寫入該專案（成員或管理者）；本月成本達上限 429 |
| `GET /ai/tasks/{id}` | `conversations.read`＋看得到該專案 |
| `GET /ai/tasks/{id}/logs` | 同上，且須是發起人，或有 `ai.tasks.manage`／`agents.read` |
| `GET /ai/tasks`、`/ai/tasks/{id}/overview` | 見 `ai_task_admin.py`（管理者任務列表） |
| `POST /ai/events/ticket` | `conversations.read`＋看得到該專案（綁使用者與專案、60 秒、一次性） |
| `GET /ai/tasks/{id}/events`、`GET /projects/{id}/events` | `?ticket=`（不收 Bearer） |
| `GET /projects/{id}/specifications`、`/specifications/{id}` | `conversations.read`＋看得到 |

看不到專案（或資源不存在）一律 404；ticket 無效、過期或已使用回 401。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import ACTIVE_STATUS, CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import (
    AgentExecution,
    AgentTask,
    Conversation,
    Message,
    Project,
    Specification,
    TaskEvent,
)
from app.models import User as UserModel
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.tasks import (
    DocumentType,
    ExecutionData,
    GenerateRequest,
    GenerateResult,
    SpecificationData,
    SpecificationItem,
    SpecificationStatus,
    TaskData,
    TicketData,
    TicketRequest,
)
from app.services import agent_tasks as tasks
from app.services import task_controls as controls
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.conversation_access import (
    claim_attachments,
    ensure_writable,
    not_found,
    serialize_messages,
    visible_conversation,
    visible_project,
)
from app.services.event_stream import event_stream, parse_last_event_id
from app.services.events import emit_task_outcome
from app.services.identity import load_permission_codes, load_role_codes
from app.services.log_sanitizer import sanitize_log
from app.services.project_scope import ProjectScope, build_scope, visible_projects
from app.services.sse_tickets import consume_ticket, issue_ticket
from app.services.task_events import publish_events, record_event
from app.services.task_failures import QUEUE_UNAVAILABLE, failure
from jb_one_agents.agents import agent_for_stage
from jb_one_agents.orchestrator import plan_generation
from jb_one_llm import AIGateway

logger = get_logger(__name__)

router = APIRouter(tags=["ai-tasks"])

ReadUser = Annotated[CurrentUser, Depends(require_permissions("conversations.read"))]
WriteUser = Annotated[CurrentUser, Depends(require_permissions("conversations.write"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

TITLE_LENGTH = 40
SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
_TASK_NOT_FOUND = "找不到這個任務"
_SPEC_NOT_FOUND = "找不到這份文件"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _factory(request: Request) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    return factory


def _title_from(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE_LENGTH else line[: TITLE_LENGTH - 1] + "…"


# 沒有專案的任務（A12 診斷，#57）只有管理者與維運角色看得到
_PLATFORM_TASK_READERS = ("ai.tasks.manage", "agents.read", "ops.incidents.read")


async def _visible_task(
    session: AsyncSession,
    scope: ProjectScope,
    task_id: uuid.UUID,
    current: CurrentUser | None = None,
) -> AgentTask:
    task = await session.scalar(
        select(AgentTask).where(
            AgentTask.id == task_id,
            AgentTask.project_id.in_(visible_projects(scope).with_only_columns(Project.id)),
        )
    )
    if task is None:
        platform = await session.get(AgentTask, task_id)
        if (
            platform is not None
            and platform.project_id is None
            and current is not None
            and any(current.has(code) for code in _PLATFORM_TASK_READERS)
        ):
            return platform
        raise not_found(_TASK_NOT_FOUND)
    return task


async def ensure_monthly_budget(
    request: Request, audit: AuditRecorder, project_id: uuid.UUID
) -> None:
    """本月 AI 成本已達 `AI_MONTHLY_BUDGET_TWD`：拒絕新任務（429）並寫稽核（#29）。"""
    gateway: AIGateway = request.app.state.ai_gateway
    summary = await gateway.monthly_usage(fresh=True)
    if summary.usage.cost_twd < summary.budget_twd:
        return
    await audit.record(
        "ai.generate.rejected",
        "project",
        project_id,
        {
            "reason": "monthly_budget_exceeded",
            "month": summary.month,
            "cost_twd": str(summary.usage.cost_twd),
            "budget_twd": str(summary.budget_twd),
        },
    )
    raise AppError(
        429,
        ErrorCode.AI_MONTHLY_BUDGET_EXCEEDED,
        f"本月 AI 成本已達上限 NT${summary.budget_twd}，暫停受理新的 AI 任務；"
        "請聯絡資訊中心調整上限，或下個月再送出",
    )


def _enqueue(request: Request, task_id: uuid.UUID) -> None:
    """交給 Celery worker（`delay`）；測試可用 `app.state.enqueue_agent_task` 換掉。"""
    enqueue = getattr(request.app.state, "enqueue_agent_task", None)
    if enqueue is None:
        from jb_one_worker.tasks import enqueue_agent_task

        enqueue = enqueue_agent_task
    enqueue(task_id)


# ---- 一句話需求 ----


@router.post(
    "/ai/generate",
    status_code=202,
    response_model=SuccessResponse[GenerateResult],
    responses=_errors(401, 403, 404, 409, 422, 429, 503),
)
async def generate(
    request: Request,
    payload: GenerateRequest,
    current: WriteUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[GenerateResult]:
    """寫入使用者訊息、建立父任務與全部階段子任務（只有需求分析會執行），交給 worker。

    回傳時任務通常還在 queued／running；
    進度看 SSE（`/projects/{id}/events`）或 `GET /ai/tasks/{id}`。
    """
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, payload.project_id)
    await ensure_writable(session, scope, project)
    await ensure_monthly_budget(request, audit, project.id)

    if payload.conversation_id is not None:
        conversation, owner = await visible_conversation(session, scope, payload.conversation_id)
        if owner.id != project.id:
            raise not_found("找不到這段對話")
        if conversation.status == "archived":
            raise AppError(409, ErrorCode.CONFLICT, "已封存的對話不能再提出需求，請先取消封存")
        busy = await session.scalar(
            select(func.count())
            .select_from(AgentTask)
            .where(
                AgentTask.conversation_id == conversation.id,
                AgentTask.parent_task_id.is_(None),
                AgentTask.status.in_(("queued", "running", "waiting_user")),
                # 合約已確認、等待程式碼生成的任務不算進行中（#52），下面會改成取消
                tasks.not_held_for_code_generation(),
            )
        )
        if busy:
            raise AppError(
                409, ErrorCode.CONFLICT, "這段對話已有進行中的 AI 任務，請等它完成後再送出新需求"
            )
    else:
        conversation = Conversation(
            project_id=project.id, title=_title_from(payload.request), created_by=current.user.id
        )
        session.add(conversation)
        await session.flush()

    plan = plan_generation()
    agents = await tasks.agents_by_code(
        session, [plan.agent_code, *(s.agent_code for s in plan.stages)]
    )
    for stage in plan.runnable_stages:
        definition = agent_for_stage(stage.stage)
        if definition is not None and not definition.uses_model:
            continue  # 平台邏輯階段（app_release 的 A11）不呼叫模型，不看 Agent 啟停
        agent = agents.get(stage.agent_code)
        if agent is None or agent.status != "enabled":
            raise AppError(409, ErrorCode.CONFLICT, f"{stage.name} Agent 目前停用，請聯絡資訊中心")

    attachments = await claim_attachments(session, project, payload.attachment_ids)
    message = Message(
        conversation_id=conversation.id,
        role="user",
        author_id=current.user.id,
        content=payload.request,
        attachments=[str(a.id) for a in attachments],
    )
    session.add(message)
    await session.flush()
    for attachment in attachments:
        attachment.message_id = message.id
        attachment.conversation_id = conversation.id

    parent, children = tasks.build_task_tree(
        plan,
        agents,
        project_id=project.id,
        conversation_id=conversation.id,
        created_by=current.user.id,
        task_input={
            "request": payload.request,
            "message_id": str(message.id),
            "attachment_ids": [str(a.id) for a in attachments],
        },
    )
    # 同一段對話送出新需求：上一個「合約已確認、等待程式碼生成」的任務已經過時，改成取消
    # （合約文件保留；新任務會產出新版需求文件與合約，#52）
    superseded_events: list[TaskEvent] = []
    for held in await tasks.held_parents(session, conversation.id):
        superseded_events += await controls.stop_tree(
            session,
            held,
            await tasks.load_children(session, held.id),
            "cancelled",
            reason={"by": "superseded_by_new_request"},
        )
    session.add(parent)
    await session.flush()
    session.add_all(children)
    await session.flush()
    message.task_id = parent.id
    await session.flush()
    await session.refresh(message)
    conversation.last_message_at = message.created_at
    if conversation.status == "completed":
        conversation.status = "open"

    message_data = (await serialize_messages(session, [message], current.user.id))[0]
    events = [
        *superseded_events,
        await record_event(
            session,
            task_id=parent.id,
            project_id=project.id,
            event_type="message.created",
            payload={"message": message_data.model_dump(mode="json") | {"is_mine": False}},
        ),
        await record_event(
            session,
            task_id=parent.id,
            project_id=project.id,
            event_type="task.status",
            payload=tasks.task_status_payload(parent),
        ),
    ]
    await session.commit()
    await publish_events(request.app.state.redis.client, events)
    await audit.record(
        "ai.task.create",
        "agent_task",
        parent.id,
        {"project_id": project.id, "conversation_id": conversation.id, "task_type": plan.task_type},
    )

    try:
        # Celery `delay()` 是同步的網路呼叫：丟到執行緒，不阻塞 event loop（#50 壓測）
        await asyncio.to_thread(_enqueue, request, parent.id)
    except Exception:
        logger.exception("agent_task_enqueue_failed", task_id=str(parent.id))
        reason = "背景工作佇列暫時無法使用，任務沒有開始執行；請稍後重新送出"
        error = failure(QUEUE_UNAVAILABLE, reason, detail_code="AI_QUEUE_UNAVAILABLE")
        await session.refresh(parent)
        if parent.status == "queued":
            tasks.transition(parent, "failed", error=error)
            await emit_task_outcome(session, parent)
            failed = await record_event(
                session,
                task_id=parent.id,
                project_id=project.id,
                event_type="task.status",
                payload=tasks.task_status_payload(parent),
            )
            await session.commit()
            await publish_events(request.app.state.redis.client, [failed])
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, reason) from None

    parent_id, conversation_id = parent.id, conversation.id
    session.expire_all()
    refreshed = await session.get(AgentTask, parent_id)
    assert refreshed is not None  # noqa: S101 - 剛建立
    return SuccessResponse(
        data=GenerateResult(
            task_id=parent_id,
            conversation_id=conversation_id,
            message=message_data,
            estimated_steps=tasks.estimated_steps(plan),
            task=await tasks.serialize_tree(session, refreshed),
        )
    )


# ---- 任務查詢 ----


@router.get(
    "/ai/tasks/{task_id}",
    response_model=SuccessResponse[TaskData],
    responses=_errors(401, 403, 404),
)
async def get_task(
    task_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[TaskData]:
    """任務與子任務（階段）、狀態、錯誤原因、累計 Token／成本、最新事件 id。"""
    scope = await build_scope(session, current)
    task = await _visible_task(session, scope, task_id, current)
    return SuccessResponse(data=await tasks.serialize_tree(session, task))


@router.get(
    "/ai/tasks/{task_id}/logs",
    response_model=SuccessResponse[list[ExecutionData]],
    responses=_errors(401, 403, 404),
)
async def get_task_logs(
    request: Request, task_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[list[ExecutionData]]:
    """任務（含子任務）的每一次執行：模型、Token、成本、engine 版本、步驟日誌。

    只有發起人與管理者（`ai.tasks.manage`、`agents.read`）看得到；同專案的其他成員 403，
    看不到專案 404。日誌輸出前再清一次金鑰與遮罩前原文（見 `services/log_sanitizer.py`）。
    """
    scope = await build_scope(session, current)
    task = await _visible_task(session, scope, task_id, current)
    root = task
    if task.parent_task_id is not None:
        root = await session.get(AgentTask, task.parent_task_id) or task
    is_initiator = root.created_by == current.user.id
    if not (is_initiator or current.has("ai.tasks.manage") or current.has("agents.read")):
        raise AppError(403, ErrorCode.FORBIDDEN, "只有任務的發起人或資訊中心可以查看執行日誌")
    gateway: AIGateway = request.app.state.ai_gateway

    def mask(text: str) -> str:
        return gateway.mask_text(text).text

    children = await tasks.load_children(session, task.id)
    stages = {task.id: task.stage, **{c.id: c.stage for c in children}}
    rows = await session.scalars(
        select(AgentExecution)
        .where(AgentExecution.task_id.in_(list(stages)))
        .order_by(AgentExecution.started_at, AgentExecution.attempt)
    )
    data = []
    for row in rows:
        execution = tasks.serialize_execution(row, stages.get(row.task_id))
        execution.log = sanitize_log(execution.log, mask)
        execution.knowledge = tasks.knowledge_hits_from_log(execution.log)
        data.append(execution)
    return SuccessResponse(data=data)


# ---- SSE ----


@router.post(
    "/ai/events/ticket",
    response_model=SuccessResponse[TicketData],
    responses=_errors(401, 403, 404, 422),
)
async def create_event_ticket(
    request: Request, payload: TicketRequest, current: ReadUser, session: SessionDep
) -> SuccessResponse[TicketData]:
    """SSE 用的一次性 ticket：綁定目前使用者與專案，60 秒內用一次就失效。"""
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, payload.project_id)
    settings = _settings(request)
    ticket = await issue_ticket(
        request.app.state.redis.client, settings, user_id=current.user.id, project_id=project.id
    )
    return SuccessResponse(
        data=TicketData(ticket=ticket, expires_in=settings.sse_ticket_ttl_seconds)
    )


async def _ticket_scope(
    request: Request, session: AsyncSession, ticket: str, project_id: uuid.UUID
) -> None:
    """ticket 無效 401；ticket 不是這個專案、或使用者已看不到這個專案 404。"""
    claims = await consume_ticket(request.app.state.redis.client, _settings(request), ticket)
    if claims is None:
        raise AppError(401, ErrorCode.UNAUTHORIZED, "事件連線憑證無效或已過期，請重新連線")
    if claims.project_id != project_id:
        raise not_found("找不到這個專案")
    user = await session.get(UserModel, claims.user_id)
    if user is None or user.status != ACTIVE_STATUS:
        raise AppError(401, ErrorCode.UNAUTHORIZED, "登入已失效，請重新登入")
    request.state.user_id = user.id
    current = CurrentUser(
        user=user,
        roles=tuple(await load_role_codes(session, user.id)),
        permissions=await load_permission_codes(session, user.id),
    )
    if not current.has("conversations.read"):
        raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
    await visible_project(session, await build_scope(session, current), project_id)


async def _sse(session: AsyncSession, stream: Any) -> StreamingResponse:
    """串流可能開很久：先把驗證用的資料庫連線還回 pool（串流內需要時另開 session）。"""
    await session.close()
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)


@router.get(
    "/projects/{project_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}, **_errors(401, 403, 404)},
)
async def project_events(
    request: Request,
    project_id: uuid.UUID,
    session: SessionDep,
    ticket: Annotated[str, Query(description="POST /ai/events/ticket 取得的一次性 ticket")],
    last_event_id_query: Annotated[
        str | None, Query(alias="last_event_id", description="重連時接續的事件 id")
    ] = None,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """整個專案的任務事件（工作區右欄）。帶 Last-Event-ID（header 或 query）會先補發較新的事件。"""
    await _ticket_scope(request, session, ticket, project_id)
    settings = _settings(request)
    return await _sse(
        session,
        event_stream(
            factory=_factory(request),
            redis=request.app.state.redis.client,
            project_id=project_id,
            last_event_id=parse_last_event_id(last_event_id_header, last_event_id_query),
            heartbeat_seconds=settings.sse_heartbeat_seconds,
        ),
    )


@router.get(
    "/ai/tasks/{task_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}, **_errors(401, 403, 404)},
)
async def task_events(
    request: Request,
    task_id: uuid.UUID,
    session: SessionDep,
    ticket: Annotated[str, Query(description="POST /ai/events/ticket 取得的一次性 ticket")],
    last_event_id_query: Annotated[str | None, Query(alias="last_event_id")] = None,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """單一任務（含子任務）的事件；沒有 Last-Event-ID 時從頭補發，任務結束後串流關閉。"""
    task = await session.get(AgentTask, task_id)
    project_id = task.project_id if task is not None else None
    if task is None or project_id is None:
        # 仍消耗 ticket，避免用來探測任務是否存在
        await consume_ticket(request.app.state.redis.client, _settings(request), ticket)
        raise not_found(_TASK_NOT_FOUND)
    await _ticket_scope(request, session, ticket, project_id)
    root = task
    if task.parent_task_id is not None:
        root = await session.get(AgentTask, task.parent_task_id) or task
    children = await tasks.load_children(session, root.id)
    ids = [root.id, *(c.id for c in children)]
    settings = _settings(request)
    return await _sse(
        session,
        event_stream(
            factory=_factory(request),
            redis=request.app.state.redis.client,
            project_id=project_id,
            last_event_id=parse_last_event_id(last_event_id_header, last_event_id_query),
            heartbeat_seconds=settings.sse_heartbeat_seconds,
            task_ids=ids,
            root_task_id=root.id,
        ),
    )


# ---- 規格文件 ----


@router.get(
    "/projects/{project_id}/specifications",
    response_model=SuccessResponse[list[SpecificationItem]],
    responses=_errors(401, 403, 404),
)
async def list_specifications(
    project_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    conversation_id: Annotated[uuid.UUID | None, Query()] = None,
    document_type: Annotated[DocumentType | None, Query()] = None,
    type_: Annotated[
        DocumentType | None, Query(alias="type", description="同 document_type（簡寫）")
    ] = None,
    status: Annotated[
        SpecificationStatus | None, Query(description="draft／confirmed／superseded")
    ] = None,
    version: Annotated[int | None, Query(ge=1)] = None,
    latest: Annotated[
        bool | None,
        Query(
            description=(
                "每段對話每種文件只回最新版本；沒給時，有 status 或 version 篩選就列全部版本"
            )
        ),
    ] = None,
) -> SuccessResponse[list[SpecificationItem]]:
    """專案的規格文件（不含內容）；預設只列最新版本，新的在前。

    `type`／`status`／`version` 可篩選（例如 `?type=prd&status=confirmed` 取已確認的 PRD）。
    """
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, project_id)
    stmt = select(Specification).where(Specification.project_id == project.id)
    if conversation_id is not None:
        stmt = stmt.where(Specification.conversation_id == conversation_id)
    document_type = document_type or type_
    if document_type is not None:
        stmt = stmt.where(Specification.document_type == document_type)
    if status is not None:
        stmt = stmt.where(Specification.status == status)
    if version is not None:
        stmt = stmt.where(Specification.version == version)
    if latest is None:
        latest = status is None and version is None
    if latest:
        newest = (
            select(
                Specification.conversation_id,
                Specification.document_type,
                func.max(Specification.version).label("version"),
            )
            .where(Specification.project_id == project.id)
            .group_by(Specification.conversation_id, Specification.document_type)
            .subquery()
        )
        stmt = stmt.join(
            newest,
            (Specification.conversation_id.is_not_distinct_from(newest.c.conversation_id))
            & (Specification.document_type == newest.c.document_type)
            & (Specification.version == newest.c.version),
        )
    rows = await session.scalars(
        stmt.order_by(Specification.created_at.desc(), Specification.document_type)
    )
    return SuccessResponse(data=[tasks.specification_item(row) for row in rows])


@router.get(
    "/specifications/{specification_id}",
    response_model=SuccessResponse[SpecificationData],
    responses=_errors(401, 403, 404),
)
async def get_specification(
    specification_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> SuccessResponse[SpecificationData]:
    scope = await build_scope(session, current)
    spec = await session.scalar(
        select(Specification).where(
            Specification.id == specification_id,
            Specification.project_id.in_(visible_projects(scope).with_only_columns(Project.id)),
        )
    )
    if spec is None:
        raise not_found(_SPEC_NOT_FOUND)
    return SuccessResponse(data=tasks.specification_data(spec))
