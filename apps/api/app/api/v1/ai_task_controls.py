"""AI 任務控制 API（P2-e，#29）：取消、重新執行、人工接管；確認文件後開始生成（#86）。

| 端點 | 權限 |
|---|---|
| `POST /ai/tasks/{id}/cancel` | `conversations.read`＋看得到專案＋（發起人或 `ai.tasks.manage`） |
| `POST /ai/tasks/{id}/retry` | 同上；只接受 failed 的任務，`retry_count >= max_retries` 回 409 |
| `POST /ai/tasks/{id}/handover` | `ai.tasks.manage`＋看得到專案 |
| `POST /ai/tasks/{id}/continue`（#86） | `conversations.write`＋專案 Owner 或任務發起人 |

continue 的檢查順序與狀態轉換見 `services/generation_gate.py`。

`{id}` 可以是父任務或子任務（一律作用在整棵任務樹）。看不到專案或任務不存在 404；
看得到但不是發起人也沒有 `ai.tasks.manage` 403；狀態不允許 409。三個操作都寫稽核。

- 取消：queued／waiting_user 直接轉 cancelled（不進 worker）；running 設 `cancel_requested`，
  worker 在下一個步驟邊界（階段開始前、每次模型呼叫前）停止並轉 cancelled。對話出現系統訊息
  「任務已取消」，對話狀態回 open。
- 重新執行：同一個任務 retry_count+1，失敗的子任務回 queued，交給 worker 建立新的
  `agent_executions`（attempt+1）。
- 人工接管：queued／running／waiting_user 直接轉 handed_over 並設 `cancel_requested`（worker
  停止），對話出現系統訊息「已由資訊中心接管」。
- Maintenance Agent 的診斷任務（#57，沒有專案）：只有 `ai.tasks.manage` 看得到、取消得了
  （其他人 404）；取消一律只設 `cancel_requested`，由 worker 停下並把異常轉「待人工處置」
  （診斷未完成）。重新執行與接管回 409——要重新診斷請在異常紀錄按「重新診斷」。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.api.v1.ai_tasks import ensure_monthly_budget
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, Project
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.tasks import TaskData
from app.services import agent_tasks as tasks
from app.services import generation_gate as gate
from app.services import task_controls as controls
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.conversation_access import not_found
from app.services.events import emit_task_outcome
from app.services.project_scope import build_scope, visible_projects
from app.services.task_events import publish_events
from app.services.task_failures import QUEUE_UNAVAILABLE, failure

logger = get_logger(__name__)

router = APIRouter(tags=["ai-tasks"])

MANAGE = "ai.tasks.manage"
WriteUser = Annotated[CurrentUser, Depends(require_permissions("conversations.write"))]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("conversations.read"))]
Manager = Annotated[CurrentUser, Depends(require_permissions(MANAGE))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

_TASK_NOT_FOUND = "找不到這個任務"
_FORBIDDEN = "只有任務的發起人或資訊中心可以操作這個任務"
_PLATFORM_TASK_CONFLICT = "異常診斷任務不能重新執行或接管；要重新診斷請在異常紀錄按「重新診斷」"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def _locked_root(
    session: AsyncSession, current: CurrentUser, task_id: uuid.UUID
) -> AgentTask:
    """看得到的任務樹的父任務（鎖住，避免與 worker 同時轉換狀態）。"""
    task = await session.get(AgentTask, task_id)
    if task is not None and task.parent_task_id is not None:
        task = await session.get(AgentTask, task.parent_task_id)
    if task is None:
        raise not_found(_TASK_NOT_FOUND)
    if task.project_id is None:
        # 診斷任務（#57）不屬於任何專案：只有管理者看得到
        if not current.has(MANAGE):
            raise not_found(_TASK_NOT_FOUND)
        locked_platform = await session.get(
            AgentTask, task.id, with_for_update=True, populate_existing=True
        )
        assert locked_platform is not None  # noqa: S101
        return locked_platform
    scope = await build_scope(session, current)
    visible = await session.scalar(
        visible_projects(scope).with_only_columns(Project.id).where(Project.id == task.project_id)
    )
    if visible is None:
        raise not_found(_TASK_NOT_FOUND)
    locked = await session.get(AgentTask, task.id, with_for_update=True, populate_existing=True)
    assert locked is not None  # noqa: S101
    return locked


def _ensure_owner_or_manager(current: CurrentUser, task: AgentTask) -> bool:
    """發起人或 `ai.tasks.manage`；回傳是不是以管理者身分操作。"""
    if task.created_by == current.user.id:
        return False
    if current.has(MANAGE):
        return True
    raise AppError(403, ErrorCode.FORBIDDEN, _FORBIDDEN)


def _enqueue(request: Request, task_id: uuid.UUID) -> None:
    """交給 Celery worker；測試可用 `app.state.enqueue_agent_task` 換掉（與 generate 相同）。"""
    enqueue = getattr(request.app.state, "enqueue_agent_task", None)
    if enqueue is None:
        from jb_one_worker.tasks import enqueue_agent_task

        enqueue = enqueue_agent_task
    enqueue(task_id)


async def _respond(session: AsyncSession, task_id: uuid.UUID) -> SuccessResponse[TaskData]:
    session.expire_all()
    task = await session.get(AgentTask, task_id)
    assert task is not None  # noqa: S101
    return SuccessResponse(data=await tasks.serialize_tree(session, task))


def _redis(request: Request) -> Any:
    return request.app.state.redis.client


# ---- 取消 ----


@router.post(
    "/ai/tasks/{task_id}/cancel",
    status_code=202,
    response_model=SuccessResponse[TaskData],
    responses=_errors(401, 403, 404, 409),
)
async def cancel_task(
    request: Request, task_id: uuid.UUID, current: ReadUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[TaskData]:
    """取消任務。執行中的任務回應時通常還是 running（`cancel_requested=true`），
    worker 停下後推 `task.status`（cancelled）。"""
    parent = await _locked_root(session, current, task_id)
    as_manager = _ensure_owner_or_manager(current, parent)
    previous = parent.status
    if previous not in controls.ACTIVE_STATUSES:
        raise AppError(409, ErrorCode.CONFLICT, "任務已經結束，不能取消")
    children = await tasks.load_children(session, parent.id)
    events = []
    if parent.project_id is None:
        # 診斷任務：worker 在下一個步驟邊界（或接手時）停止，並把異常轉「待人工處置」
        parent.cancel_requested = True
    elif previous == "running":
        parent.cancel_requested = True
        for child in children:
            if child.status in controls.ACTIVE_STATUSES:
                child.cancel_requested = True
    else:
        events = await controls.stop_tree(
            session, parent, children, "cancelled", reason={"by": str(current.user.id)}
        )
        events += await controls.refresh_queue_positions(session)
    await session.commit()
    await publish_events(_redis(request), events)
    await audit.record(
        "ai.task.cancel",
        "agent_task",
        parent.id,
        {
            "project_id": parent.project_id,
            "previous_status": previous,
            "as_manager": as_manager,
        },
    )
    return await _respond(session, parent.id)


# ---- 重新執行 ----


@router.post(
    "/ai/tasks/{task_id}/retry",
    status_code=202,
    response_model=SuccessResponse[TaskData],
    responses=_errors(401, 403, 404, 409, 503),
)
async def retry_task(
    request: Request, task_id: uuid.UUID, current: ReadUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[TaskData]:
    """重新執行失敗的任務（同一個任務、新的執行紀錄）。"""
    parent = await _locked_root(session, current, task_id)
    as_manager = _ensure_owner_or_manager(current, parent)
    if parent.project_id is None:
        raise AppError(409, ErrorCode.CONFLICT, _PLATFORM_TASK_CONFLICT)
    if parent.status != "failed":
        raise AppError(409, ErrorCode.CONFLICT, "只有失敗的任務可以重新執行")
    if parent.retry_count >= parent.max_retries:
        raise AppError(
            409,
            ErrorCode.AI_RETRY_LIMIT_REACHED,
            f"這個任務已重新執行 {parent.retry_count} 次，達到上限 {parent.max_retries} 次；"
            "請調整需求後重新送出，或聯絡資訊中心",
        )
    children = await tasks.load_children(session, parent.id)
    events = await controls.prepare_retry(session, parent, children)
    retry_count = parent.retry_count
    await session.commit()
    await publish_events(_redis(request), events)
    await audit.record(
        "ai.task.retry",
        "agent_task",
        parent.id,
        {"project_id": parent.project_id, "retry_count": retry_count, "as_manager": as_manager},
    )
    try:
        # Celery `delay()` 是同步的網路呼叫：丟到執行緒，不阻塞 event loop（#50 壓測）
        await asyncio.to_thread(_enqueue, request, parent.id)
    except Exception:
        logger.exception("agent_task_enqueue_failed", task_id=str(parent.id))
        reason = "背景工作佇列暫時無法使用，任務沒有開始執行；請稍後重新送出"
        session.expire_all()
        locked = await session.get(AgentTask, parent.id, with_for_update=True)
        if locked is not None and locked.status == "queued":
            error = failure(QUEUE_UNAVAILABLE, reason, detail_code="AI_QUEUE_UNAVAILABLE")
            tasks.transition(locked, "failed", error=error)
            await emit_task_outcome(session, locked)
            event = await controls.status_event(session, locked)
            await session.commit()
            await publish_events(_redis(request), [event])
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, reason) from None
    return await _respond(session, parent.id)


# ---- 人工接管 ----


@router.post(
    "/ai/tasks/{task_id}/handover",
    status_code=202,
    response_model=SuccessResponse[TaskData],
    responses=_errors(401, 403, 404, 409),
)
async def handover_task(
    request: Request, task_id: uuid.UUID, current: Manager, session: SessionDep, audit: AuditDep
) -> SuccessResponse[TaskData]:
    """資訊中心人工接管：任務 handed_over、Agent 停止、對話出現系統訊息。"""
    parent = await _locked_root(session, current, task_id)
    previous = parent.status
    if parent.project_id is None:
        raise AppError(409, ErrorCode.CONFLICT, _PLATFORM_TASK_CONFLICT)
    if previous not in controls.ACTIVE_STATUSES:
        raise AppError(409, ErrorCode.CONFLICT, "任務已經結束，不能接管")
    children = await tasks.load_children(session, parent.id)
    events = await controls.stop_tree(
        session, parent, children, "handed_over", reason={"by": str(current.user.id)}
    )
    events += await controls.refresh_queue_positions(session)
    await session.commit()
    await publish_events(_redis(request), events)
    await audit.record(
        "ai.task.handover",
        "agent_task",
        parent.id,
        {"project_id": parent.project_id, "previous_status": previous},
    )
    return await _respond(session, parent.id)


# ---- 確認文件後開始生成（#86）----


@router.post(
    "/ai/tasks/{task_id}/continue",
    status_code=202,
    response_model=SuccessResponse[TaskData],
    responses=_errors(401, 403, 404, 409, 429, 503),
)
async def continue_task(
    request: Request, task_id: uuid.UUID, current: WriteUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[TaskData]:
    """需求文件都確認後開始生成應用：父任務 `waiting_user → queued`，交給 worker 跑 Metadata 階段。

    只有專案 Owner 或任務發起人可以；這一版六份文件要全部已確認。
    """
    parent = await _locked_root(session, current, task_id)
    root_id, project_id = parent.id, parent.project_id  # commit／expire 之後不能再讀 ORM 屬性
    if parent.task_type != "generate" or project_id is None:
        raise not_found(_TASK_NOT_FOUND)
    version = await gate.validate_continue(session, current, parent)
    await ensure_monthly_budget(request, audit, project_id)
    events = await gate.apply_continue(session, current, parent, version)
    await session.commit()
    await publish_events(_redis(request), events)
    await audit.record(
        "ai.task.continue",
        "agent_task",
        root_id,
        {"task_id": root_id, "project_id": project_id, "documents_version": version},
    )
    try:
        await asyncio.to_thread(_enqueue, request, root_id)
    except Exception:
        logger.exception("agent_task_enqueue_failed", task_id=str(root_id))
        reason = "背景工作佇列暫時無法使用，應用生成沒有開始；請稍後按「重新執行」"
        session.expire_all()
        locked = await session.get(AgentTask, root_id, with_for_update=True)
        if locked is not None and locked.status == "queued":
            error = failure(QUEUE_UNAVAILABLE, reason, detail_code="AI_QUEUE_UNAVAILABLE")
            tasks.transition(locked, "failed", error=error)
            await emit_task_outcome(session, locked)
            event = await controls.status_event(session, locked)
            await session.commit()
            await publish_events(_redis(request), [event])
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, reason) from None
    return await _respond(session, root_id)
