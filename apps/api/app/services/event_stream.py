"""SSE 串流：先從資料庫補發較新的事件，再訂閱 Redis 即時推播。

順序：訂閱 Redis channel → 查 `task_events`（id > Last-Event-ID）送出 → 讀 pub/sub，id 不大於已送出
的就略過（補發與即時推播重疊時去重）。沒有事件時每 `heartbeat_seconds` 送一個 `heartbeat`
（不帶 id，不影響 Last-Event-ID）。

- 任務串流（`task_ids` 有值）：沒有 Last-Event-ID 時從頭補發這個任務的全部事件；父任務進入
  終止狀態（succeeded／failed／cancelled／handed_over）後送出該事件就結束串流；補發時以父任務
  目前的狀態判斷（失敗後重新執行過的任務會補發到最新，#29）。
- Project 串流：沒有 Last-Event-ID 時只送連線之後的新事件（畫面先用 REST 取現況，再帶任務的
  `last_event_id` 接續）。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator, Collection
from datetime import UTC, datetime
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import AgentTask, TaskEvent
from app.services.task_events import channel, serialize_event
from jb_one_agents.orchestrator import TERMINAL_STATUSES

REPLAY_LIMIT = 2000
RETRY_MILLISECONDS = 3000
_POLL_SECONDS = 1.0


def format_event(event: dict[str, Any]) -> bytes:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event['id']}\nevent: {event['event_type']}\ndata: {data}\n\n".encode()


def format_heartbeat() -> bytes:
    data = json.dumps({"event_type": "heartbeat", "at": datetime.now(UTC).isoformat()})
    return f"event: heartbeat\ndata: {data}\n\n".encode()


def parse_last_event_id(*values: str | None) -> int | None:
    for value in values:
        if value and value.strip().isdigit():
            return int(value.strip())
    return None


def _ends_stream(event: dict[str, Any], root_task_id: uuid.UUID | None) -> bool:
    if root_task_id is None or event.get("event_type") != "task.status":
        return False
    payload = event.get("payload") or {}
    return payload.get("task_id") == str(root_task_id) and payload.get("status") in (
        TERMINAL_STATUSES
    )


async def _root_finished(
    factory: async_sessionmaker[AsyncSession], root_task_id: uuid.UUID
) -> bool:
    async with factory() as session:
        status = await session.scalar(select(AgentTask.status).where(AgentTask.id == root_task_id))
    return status in TERMINAL_STATUSES


async def event_stream(
    *,
    factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    project_id: uuid.UUID,
    last_event_id: int | None,
    heartbeat_seconds: float,
    task_ids: Collection[uuid.UUID] | None = None,
    root_task_id: uuid.UUID | None = None,
) -> AsyncIterator[bytes]:
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel(project_id))
    wanted = {str(t) for t in task_ids} if task_ids is not None else None
    try:
        sent = last_event_id or 0
        replay = task_ids is not None or last_event_id is not None
        events: list[dict[str, Any]] = []
        if replay:
            stmt = select(TaskEvent).where(TaskEvent.project_id == project_id, TaskEvent.id > sent)
            if task_ids is not None:
                stmt = stmt.where(TaskEvent.task_id.in_(list(task_ids)))
            async with factory() as session:
                rows = await session.scalars(stmt.order_by(TaskEvent.id).limit(REPLAY_LIMIT))
                events = [serialize_event(row) for row in rows]
        yield f"retry: {RETRY_MILLISECONDS}\n\n".encode()
        for event in events:
            # 補發時不在中途的終止事件停下：失敗後可能已重新執行（#29），以目前狀態為準
            yield format_event(event)
            sent = event["id"]
        if root_task_id is not None and await _root_finished(factory, root_task_id):
            return

        last_write = time.monotonic()
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=min(_POLL_SECONDS, heartbeat_seconds)
            )
            if message is None or message.get("type") != "message":
                if time.monotonic() - last_write >= heartbeat_seconds:
                    yield format_heartbeat()
                    last_write = time.monotonic()
                continue
            try:
                event = json.loads(message["data"])
                event_id = int(event["id"])
            except (ValueError, KeyError, TypeError):
                continue
            if event_id <= sent or (wanted is not None and event.get("task_id") not in wanted):
                continue
            yield format_event(event)
            sent = event_id
            last_write = time.monotonic()
            if _ends_stream(event, root_task_id):
                return
    finally:
        try:
            await pubsub.unsubscribe()
        finally:
            await pubsub.aclose()
