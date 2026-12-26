"""事件分送到流程（#62）：廣播一筆＋每條 active 訂閱流程一筆副本；投遞送到各自的 webhook path；
停用後未送出的副本擋下。

投遞程序用真的 `OutboxDispatcher`，n8n 用 httpx.MockTransport 記下收到的網址；連真的 PostgreSQL。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select, update

from app.models import AutomationDeliveryState, AutomationFlow, EventOutbox
from app.services import events
from app.services.event_delivery import (
    EVENT_ID_HEADER,
    SIGNATURE_HEADER,
    OutboxDispatcher,
    verify_signature,
)
from tests.automation_helpers import FLOWS, FlowWorld, flow_world
from tests.conftest import ClientFactory
from tests.outbox_helpers import SECRET, WEBHOOK_URL, automation_settings
from tests.project_helpers import make_project

pytestmark = pytest.mark.integration

INTERNAL_URL = "http://n8n-internal:5678"


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[FlowWorld]:
    async with flow_world(migrated_database, make_auth_client) as value:
        async with value.factory() as session:
            await session.execute(delete(EventOutbox))
            await session.execute(delete(AutomationDeliveryState))
            await session.commit()
        yield value


class Recorder:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json={"ok": True})

    def urls_for(self, event_id: uuid.UUID) -> list[str]:
        return [
            str(request.url)
            for request in self.requests
            if request.headers.get(EVENT_ID_HEADER) == str(event_id)
        ]


async def _emit(world: FlowWorld, project_id: str) -> uuid.UUID:
    async with world.factory() as session:
        event = await events.emit_event(
            session,
            events.SPECIFICATION_CONFIRMED,
            project_id=uuid.UUID(project_id),
            actor_user_id=world.owner.id,
            data={"specification": {"id": "spec-1", "status": "confirmed"}},
        )
        await session.commit()
        return event.id


async def _rows(world: FlowWorld, **filters: Any) -> list[EventOutbox]:
    async with world.factory() as session:
        stmt = select(EventOutbox).order_by(EventOutbox.created_at)
        for key, value in filters.items():
            stmt = stmt.where(getattr(EventOutbox, key) == value)
        return list(await session.scalars(stmt))


def _dispatcher(world: FlowWorld, recorder: Recorder) -> tuple[OutboxDispatcher, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder.handler))
    settings = automation_settings(n8n_internal_url=INTERNAL_URL)
    return OutboxDispatcher(world.factory, settings, client), client


async def test_emit_writes_broadcast_and_copies_for_active_subscribers(world: FlowWorld) -> None:
    first = await world.active_flow()
    second = await world.active_flow()
    draft = await world.create_flow()
    other_type = await world.active_flow(trigger_event_type=events.AGENT_TASK_FAILED)
    other_project = await make_project(world.outsider, "另一個專案")
    elsewhere = await world.active_flow(project_id=str(other_project["id"]))

    event_id = await _emit(world, world.project_id)
    rows = await _rows(world)
    [broadcast] = [row for row in rows if row.target_flow_id is None]
    assert broadcast.id == event_id
    assert "flow_id" not in broadcast.payload
    copies = {str(row.target_flow_id): row for row in rows if row.target_flow_id is not None}
    assert set(copies) == {first["id"], second["id"]}
    assert draft["id"] not in copies and other_type["id"] not in copies
    assert elsewhere["id"] not in copies
    for flow_id, row in copies.items():
        assert row.event_type == events.SPECIFICATION_CONFIRMED
        assert row.payload["flow_id"] == flow_id
        assert row.payload["source_event_id"] == str(event_id)
        assert row.payload["specification"] == {"id": "spec-1", "status": "confirmed"}
        assert row.occurred_at == broadcast.occurred_at
        assert row.actor_user_id == broadcast.actor_user_id
        assert row.status == "pending"


async def test_schedule_tick_requires_target(world: FlowWorld) -> None:
    async with world.factory() as session:
        with pytest.raises(ValueError, match="target_flow_id"):
            await events.emit_event(
                session,
                events.SCHEDULE_TICK,
                project_id=uuid.UUID(world.project_id),
                actor_user_id=None,
                data={},
            )


async def test_dispatch_sends_copies_to_flow_webhook(world: FlowWorld) -> None:
    flow = await world.active_flow()
    event_id = await _emit(world, world.project_id)
    [copy] = await _rows(world, target_flow_id=uuid.UUID(flow["id"]))
    recorder = Recorder()
    dispatcher, client = _dispatcher(world, recorder)
    try:
        report = await dispatcher.dispatch_once()
    finally:
        await client.aclose()
    assert report.delivered == 2
    assert recorder.urls_for(event_id) == [WEBHOOK_URL]
    assert recorder.urls_for(copy.id) == [f"{INTERNAL_URL}/webhook/jb-one-flows/{flow['id']}"]
    [sent] = [r for r in recorder.requests if r.headers.get(EVENT_ID_HEADER) == str(copy.id)]
    assert verify_signature(
        SECRET,
        timestamp=sent.headers["x-jb-timestamp"],
        body=sent.content,
        signature=sent.headers[SIGNATURE_HEADER],
    )
    assert {row.status for row in await _rows(world)} == {"delivered"}


async def test_deactivate_blocks_pending_copies(world: FlowWorld) -> None:
    flow = await world.active_flow()
    await _emit(world, world.project_id)
    response = await world.admin.post(f"{FLOWS}/{flow['id']}/deactivate", {})
    assert response.status_code == 200, response.text
    [copy] = await _rows(world, target_flow_id=uuid.UUID(flow["id"]))
    assert copy.status == "failed" and copy.last_error == "流程已停用，未投遞"
    [broadcast] = await _rows(world, target_flow_id=None)
    assert broadcast.status == "pending"


async def test_claim_drops_copies_of_inactive_flows(world: FlowWorld) -> None:
    flow = await world.active_flow()
    copy_id = await world.emit_copy(flow["id"])
    async with world.factory() as session:
        # 繞過 API 直接改狀態（模擬停用與認領之間的競賽）
        await session.execute(
            update(AutomationFlow)
            .where(AutomationFlow.id == uuid.UUID(flow["id"]))
            .values(status="disabled")
        )
        await session.commit()
    recorder = Recorder()
    dispatcher, client = _dispatcher(world, recorder)
    try:
        report = await dispatcher.dispatch_once()
    finally:
        await client.aclose()
    assert report.claimed == 0
    assert recorder.requests == []
    async with world.factory() as session:
        row = await session.get(EventOutbox, copy_id)
        assert row is not None
        assert row.status == "failed" and row.last_error == "流程未啟用，未投遞"
        assert row.locked_until is None
