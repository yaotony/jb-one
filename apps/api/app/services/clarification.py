"""使用者回覆 Agent 的釐清問題（#28）。

`POST /conversations/{id}/messages`：對話裡有 waiting_user 的任務時，訊息預設視為回覆它
（或以 `reply_to_task_id` 指定）。回覆會：

1. 訊息的 `task_id` 指向該父任務，推 `message.created`；
2. 等待中的子任務改回 queued（推 `task.status`），對話狀態改回 open；
3. commit 後把父任務交給 worker，worker 從子任務的 `result.checkpoint` 接續（已完成的步驟不重跑）。

排入佇列失敗時任務標成 failed（人話原因），訊息仍然保留。
"""

from __future__ import annotations

import uuid

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, Conversation, Message, TaskEvent
from app.schemas.common import ErrorCode
from app.services import agent_tasks as tasks
from app.services.events import emit_task_outcome
from app.services.task_events import publish_events, record_event
from app.services.task_failures import QUEUE_UNAVAILABLE, failure
from jb_one_agents.agents import agent_for_stage

logger = get_logger(__name__)

QUEUE_UNAVAILABLE_MESSAGE = "背景工作佇列暫時無法使用，AI 沒有接著處理你的回覆"


def enqueue_agent_task(request: Request, task_id: uuid.UUID) -> None:
    """交給 Celery worker（`delay`）；測試可用 `app.state.enqueue_agent_task` 換掉。"""
    enqueue = getattr(request.app.state, "enqueue_agent_task", None)
    if enqueue is None:
        from jb_one_worker.tasks import enqueue_agent_task as default_enqueue

        enqueue = default_enqueue
    enqueue(task_id)


async def attach_reply(
    session: AsyncSession,
    conversation: Conversation,
    message: Message,
    reply_to_task_id: uuid.UUID | None,
) -> tuple[AgentTask | None, list[TaskEvent]]:
    """訊息若是在回覆釐清：掛到任務、子任務重新排入（呼叫端 commit 後再 `resume`）。

    指定的 `reply_to_task_id` 不是這段對話裡等待回覆的任務時回 409。
    """
    parent = await tasks.waiting_parent(session, conversation.id, reply_to_task_id)
    if parent is None:
        if reply_to_task_id is not None:
            raise AppError(409, ErrorCode.CONFLICT, "這個任務目前不在等待你的回覆")
        return None, []
    message.task_id = parent.id
    events = await tasks.requeue_after_reply(session, parent)
    if conversation.status != "archived":
        conversation.status = "open"
    return parent, events


async def message_event(
    session: AsyncSession, parent: AgentTask, message_payload: dict[str, object]
) -> TaskEvent:
    return await record_event(
        session,
        task_id=parent.id,
        project_id=parent.project_id,
        event_type="message.created",
        payload={"message": message_payload},
    )


async def resume(request: Request, session: AsyncSession, parent_id: uuid.UUID) -> None:
    """已 commit 的回覆 → 交給 worker；佇列不可用時把任務標成 failed。"""
    try:
        enqueue_agent_task(request, parent_id)
    except Exception:
        logger.exception("agent_task_enqueue_failed", task_id=str(parent_id))
        await _mark_queue_failure(request, session, parent_id)


async def _mark_queue_failure(
    request: Request, session: AsyncSession, parent_id: uuid.UUID
) -> None:
    error = failure(
        QUEUE_UNAVAILABLE, QUEUE_UNAVAILABLE_MESSAGE, detail_code="AI_QUEUE_UNAVAILABLE"
    )
    parent = await session.get(AgentTask, parent_id, with_for_update=True)
    if parent is None or parent.status != "waiting_user":
        return
    events: list[TaskEvent] = []
    for child in await tasks.load_children(session, parent.id):
        if child.status == "queued" and agent_for_stage(child.stage or "") is not None:
            tasks.transition(child, "failed", error={**error, "stage": child.stage})
    tasks.transition(parent, "failed", error=error)
    await emit_task_outcome(session, parent)
    events.append(
        await record_event(
            session,
            task_id=parent.id,
            project_id=parent.project_id,
            event_type="task.status",
            payload=tasks.task_status_payload(parent),
        )
    )
    await session.commit()
    await publish_events(request.app.state.redis.client, events)
