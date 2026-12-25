"""任務控制（#29）：取消、人工接管、重新執行、併發排隊的位置。api 與 worker 共用。

- 停止任務樹（`stop_tree`）：父任務與尚未結束的子任務轉成 cancelled／handed_over，執行中的
  `agent_executions` 標成 cancelled，對話寫系統訊息（「任務已取消」／「已由資訊中心接管」），
  對話狀態回 open。呼叫端在同一個交易裡拿到事件，commit 後 `publish_events`。
- 排隊（`refresh_queue_positions`）：worker 因同時執行上限而延後的父任務，`result.queue_position`
  依建立時間（FIFO）排 1、2、3…；位置變了就推 `task.status`（payload 帶 `queue_position`）。
  只有被 worker 延後過的任務（`result` 有 `queue_position`）才算排隊中，剛建立還沒被 worker
  接手的任務不算。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentExecution, AgentTask, Conversation, Message, TaskEvent
from app.services import agent_tasks as tasks
from app.services.conversation_access import serialize_messages
from app.services.task_events import record_event

ACTIVE_STATUSES: frozenset[str] = frozenset({"queued", "running", "waiting_user"})
CANCELLED_MESSAGE = "任務已取消"
HANDED_OVER_MESSAGE = "已由資訊中心接管"
QUEUE_KEY = "queue_position"
# 重新執行時寫在子任務 input：Token 預算從這次 attempt 起重新計算（每次執行各有完整預算）
BUDGET_FROM_ATTEMPT_KEY = "budget_from_attempt"

_NOBODY = uuid.UUID(int=0)


async def _event(session: AsyncSession, task: AgentTask, payload: dict[str, Any]) -> TaskEvent:
    return await record_event(
        session,
        task_id=task.id,
        project_id=task.project_id,
        event_type="task.status",
        payload=payload,
    )


async def status_event(session: AsyncSession, task: AgentTask) -> TaskEvent:
    return await _event(session, task, tasks.task_status_payload(task))


async def post_system_message(session: AsyncSession, parent: AgentTask, content: str) -> TaskEvent:
    """對話裡的系統訊息（role=system），並推 `message.created`。"""
    assert parent.conversation_id is not None  # noqa: S101 - generate 任務一定有對話
    message = Message(
        conversation_id=parent.conversation_id, role="system", content=content, task_id=parent.id
    )
    session.add(message)
    await session.flush()
    await session.refresh(message)
    conversation = await session.get(Conversation, parent.conversation_id, with_for_update=True)
    if conversation is not None:
        conversation.last_message_at = message.created_at
        if conversation.status != "archived":
            conversation.status = "open"
    data = (await serialize_messages(session, [message], _NOBODY))[0]
    return await record_event(
        session,
        task_id=parent.id,
        project_id=parent.project_id,
        event_type="message.created",
        payload={"message": data.model_dump(mode="json")},
    )


def _without_queue(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if not result or QUEUE_KEY not in result:
        return result
    rest = {k: v for k, v in result.items() if k != QUEUE_KEY}
    return rest or None


async def stop_tree(
    session: AsyncSession,
    parent: AgentTask,
    children: Sequence[AgentTask],
    target: str,
    *,
    reason: dict[str, Any] | None = None,
) -> list[TaskEvent]:
    """父任務與尚未結束的子任務轉成 `target`（cancelled／handed_over），寫系統訊息。

    呼叫端要先鎖住父任務（`with_for_update`）並確認它還在 queued／running／waiting_user。
    """
    moment = tasks.now()
    events: list[TaskEvent] = []
    for child in children:
        if child.status not in ACTIVE_STATUSES:
            continue
        child.cancel_requested = True
        tasks.transition(child, target, at=moment)
        events.append(await status_event(session, child))
    child_ids = [c.id for c in children]
    if child_ids:
        running = await session.scalars(
            select(AgentExecution)
            .where(AgentExecution.task_id.in_(child_ids), AgentExecution.status == "running")
            .with_for_update()
        )
        for execution in running:
            execution.status = "cancelled"
            execution.completed_at = moment
            execution.log = [
                *execution.log,
                {"at": moment.isoformat(), "type": "status", "status": target, **(reason or {})},
            ]
    parent.cancel_requested = True
    parent.result = _without_queue(parent.result)
    tasks.transition(parent, target, at=moment)
    events.append(await status_event(session, parent))
    content = HANDED_OVER_MESSAGE if target == "handed_over" else CANCELLED_MESSAGE
    events.append(await post_system_message(session, parent, content))
    return events


async def prepare_retry(
    session: AsyncSession, parent: AgentTask, children: Sequence[AgentTask]
) -> list[TaskEvent]:
    """失敗的任務回到 queued：retry_count+1、清掉錯誤；失敗的子任務也回 queued。

    新的 `agent_executions`（attempt+1）由 worker 開始執行階段時建立。
    """
    events: list[TaskEvent] = []
    for child in children:
        if child.status != "failed":
            continue
        last_attempt = await session.scalar(
            select(func.max(AgentExecution.attempt)).where(AgentExecution.task_id == child.id)
        )
        tasks.transition(child, "queued")
        child.error = None
        child.result = None
        child.completed_at = None
        child.cancel_requested = False
        child.input = {**(child.input or {}), BUDGET_FROM_ATTEMPT_KEY: int(last_attempt or 0) + 1}
        events.append(await status_event(session, child))
    tasks.transition(parent, "queued")
    parent.retry_count += 1
    parent.error = None
    parent.result = None
    parent.completed_at = None
    parent.cancel_requested = False
    events.append(await status_event(session, parent))
    return events


# ---- 排隊 ----


async def deferred_queue(session: AsyncSession) -> list[AgentTask]:
    """被 worker 延後、仍在排隊的父任務（FIFO：建立時間）。"""
    rows = await session.scalars(
        select(AgentTask)
        .where(
            AgentTask.parent_task_id.is_(None),
            AgentTask.status == "queued",
            AgentTask.cancel_requested.is_(False),
            AgentTask.result.has_key(QUEUE_KEY),
        )
        .order_by(AgentTask.created_at, AgentTask.id)
    )
    return list(rows)


async def refresh_queue_positions(session: AsyncSession) -> list[TaskEvent]:
    """重新編排隊位置；位置有變的任務推 `task.status`（帶 `queue_position`）。"""
    events: list[TaskEvent] = []
    for index, task in enumerate(await deferred_queue(session), start=1):
        if (task.result or {}).get(QUEUE_KEY) != index:
            task.result = {**(task.result or {}), QUEUE_KEY: index}
            events.append(await status_event(session, task))
    return events


async def mark_deferred(session: AsyncSession, task: AgentTask) -> list[TaskEvent]:
    """worker 因同時執行上限延後這個任務：寫入排隊標記並重排位置。"""
    if QUEUE_KEY not in (task.result or {}):
        task.result = {**(task.result or {}), QUEUE_KEY: 0}
        await session.flush()
    return await refresh_queue_positions(session)


def clear_deferred(task: AgentTask) -> None:
    """拿到執行名額：移除排隊標記（之後由 worker 轉 running）。"""
    task.result = _without_queue(task.result)
