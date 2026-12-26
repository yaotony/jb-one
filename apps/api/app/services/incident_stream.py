"""維運中心的 SSE 串流（#48）：異常紀錄事件 `incident.created`／`.updated`／`.action`。

沿用 Phase 2 任務串流的格式與做法（`event_stream.format_event`、`retry:`、心跳、Last-Event-ID）：

1. 先訂閱 Redis channel `ops:incidents`。
2. 有 Last-Event-ID 時從 `incident_events` 補發 id 較大的事件；沒有時只送連線之後的新事件
   （畫面先用 REST 取現況）。
3. 之後讀 pub/sub，id 不大於已送出的略過；另外每 `poll_seconds` 從資料庫補抓一次（worker
   或備份服務推播失敗時也不會漏）。沒有事件時每 `heartbeat_seconds` 送 `heartbeat`。

`incident_id` 有值時只送那一筆異常的事件（詳情頁）。事件 data 帶當下的異常摘要（`incident`）。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Incident, IncidentEvent
from app.services.event_stream import RETRY_MILLISECONDS, format_event, format_heartbeat
from app.services.incidents import CHANNEL, serialize_event

REPLAY_LIMIT = 2000
_PUBSUB_SECONDS = 1.0


async def _events_after(
    factory: async_sessionmaker[AsyncSession], after: int, incident_id: uuid.UUID | None
) -> list[dict[str, Any]]:
    stmt = (
        select(IncidentEvent, Incident)
        .join(Incident, Incident.id == IncidentEvent.incident_id)
        .where(IncidentEvent.id > after)
    )
    if incident_id is not None:
        stmt = stmt.where(IncidentEvent.incident_id == incident_id)
    async with factory() as session:
        rows = await session.execute(stmt.order_by(IncidentEvent.id).limit(REPLAY_LIMIT))
        return [serialize_event(event, incident) for event, incident in rows.all()]


async def _latest_id(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        value = await session.scalar(select(func.max(IncidentEvent.id)))
    return int(value or 0)


async def incident_stream(
    *,
    factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    last_event_id: int | None,
    heartbeat_seconds: float,
    poll_seconds: float = 5.0,
    incident_id: uuid.UUID | None = None,
) -> AsyncIterator[bytes]:
    pubsub = redis.pubsub()
    await pubsub.subscribe(CHANNEL)
    wanted = None if incident_id is None else str(incident_id)
    try:
        if last_event_id is None:
            sent = await _latest_id(factory)
            events: list[dict[str, Any]] = []
        else:
            sent = last_event_id
            events = await _events_after(factory, sent, incident_id)
        yield f"retry: {RETRY_MILLISECONDS}\n\n".encode()
        for event in events:
            yield format_event(event)
            sent = event["id"]

        last_write = last_poll = time.monotonic()
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=min(_PUBSUB_SECONDS, heartbeat_seconds, poll_seconds),
            )
            batch: list[dict[str, Any]] = []
            if message is not None and message.get("type") == "message":
                parsed: dict[str, Any] | None
                try:
                    parsed = json.loads(message["data"])
                    int(parsed["id"])
                except (ValueError, KeyError, TypeError):
                    parsed = None
                if parsed is not None and (wanted is None or parsed.get("incident_id") == wanted):
                    batch.append(parsed)
            if time.monotonic() - last_poll >= poll_seconds:
                batch.extend(await _events_after(factory, sent, incident_id))
                last_poll = time.monotonic()
            for event in sorted(batch, key=lambda e: int(e["id"])):
                if int(event["id"]) <= sent:
                    continue
                yield format_event(event)
                sent = int(event["id"])
                last_write = time.monotonic()
            if time.monotonic() - last_write >= heartbeat_seconds:
                yield format_heartbeat()
                last_write = time.monotonic()
    finally:
        try:
            await pubsub.unsubscribe()
        finally:
            await pubsub.aclose()
