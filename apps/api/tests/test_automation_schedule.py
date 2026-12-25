"""平台排程（#62）：cron 正規化、下次觸發時間（Asia/Taipei → UTC）、到期只發一次 tick（樂觀鎖）。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core.errors import AppError
from app.models import AutomationFlow, EventOutbox
from app.services import events
from app.services.automation_schedule import (
    _tick_one,
    next_fire,
    normalize_cron,
    run_due_schedules,
)
from tests.automation_helpers import FlowWorld, flow_world
from tests.conftest import ClientFactory
from tests.outbox_helpers import automation_settings

# ---- 純函式 ----


def test_normalize_cron_accepts_five_numeric_fields() -> None:
    assert normalize_cron("  0   9 * * 1-5 ") == "0 9 * * 1-5"
    assert normalize_cron("*/15 8-18 1,15 * *") == "*/15 8-18 1,15 * *"


@pytest.mark.parametrize(
    "expr", ["0 9 * *", "0 0 9 * * *", "@daily", "0 9 * JAN *", "61 * * * *", "", "0 9 ? * *"]
)
def test_normalize_cron_rejects(expr: str) -> None:
    with pytest.raises(AppError) as info:
        normalize_cron(expr)
    assert info.value.status_code == 422
    assert info.value.message == "cron 格式錯誤：需要 5 個欄位（分 時 日 月 週）"


def test_next_fire_uses_taipei_and_returns_utc() -> None:
    after = datetime(2026, 12, 25, 0, 30, tzinfo=UTC)  # 台北 08:30
    upcoming = next_fire("0 9 * * *", "Asia/Taipei", after)
    assert upcoming == datetime(2026, 12, 25, 1, 0, tzinfo=UTC)  # 台北 09:00
    assert upcoming.tzinfo is not None and upcoming.utcoffset() == timedelta(0)
    # 嚴格晚於：剛好在觸發時間點時取下一次
    assert next_fire("0 9 * * *", "Asia/Taipei", upcoming) == datetime(
        2026, 12, 26, 1, 0, tzinfo=UTC
    )
    assert next_fire("*/5 * * * *", "UTC", after) == datetime(2026, 12, 25, 0, 35, tzinfo=UTC)


# ---- 到期觸發（連真的 PostgreSQL） ----


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[FlowWorld]:
    async with flow_world(migrated_database, make_auth_client) as value:
        yield value


async def _schedule_flow(world: FlowWorld, due: datetime | None) -> uuid.UUID:
    flow = await world.active_flow(trigger_event_type=events.SCHEDULE_TICK, cron="0 9 * * *")
    flow_id = uuid.UUID(flow["id"])
    async with world.factory() as session:
        await session.execute(
            update(AutomationFlow).where(AutomationFlow.id == flow_id).values(next_run_at=due)
        )
        await session.commit()
    return flow_id


async def _ticks(world: FlowWorld, flow_id: uuid.UUID) -> list[EventOutbox]:
    async with world.factory() as session:
        return list(
            await session.scalars(
                select(EventOutbox).where(
                    EventOutbox.target_flow_id == flow_id,
                    EventOutbox.event_type == events.SCHEDULE_TICK,
                )
            )
        )


@pytest.mark.integration
async def test_run_due_schedules_fires_once(world: FlowWorld) -> None:
    now = datetime.now(UTC)
    due = now - timedelta(hours=3)  # 錯過好幾次也只發一次
    flow_id = await _schedule_flow(world, due)
    settings = automation_settings()

    first = await run_due_schedules(world.factory, settings, now=now)
    second = await run_due_schedules(world.factory, settings, now=now)
    assert flow_id in first and flow_id not in second

    [tick] = await _ticks(world, flow_id)
    assert tick.status == "pending" and tick.actor_user_id is None
    assert str(tick.project_id) == world.project_id
    assert tick.payload["flow_id"] == str(flow_id)
    assert tick.payload["scheduled_for"] == due.isoformat()
    assert tick.payload["project"] == {"id": world.project_id, "name": world.project["name"]}
    assert tick.payload["flow_name"]
    async with world.factory() as session:
        flow = await session.get(AutomationFlow, flow_id)
        assert flow is not None and flow.next_run_at is not None
        assert flow.next_run_at > now
    # 排程事件只有副本，沒有廣播
    async with world.factory() as session:
        broadcast = await session.scalar(
            select(EventOutbox).where(
                EventOutbox.event_type == events.SCHEDULE_TICK,
                EventOutbox.target_flow_id.is_(None),
            )
        )
    assert broadcast is None


@pytest.mark.integration
async def test_concurrent_rounds_fire_once(world: FlowWorld) -> None:
    now = datetime.now(UTC)
    flow_id = await _schedule_flow(world, now - timedelta(minutes=1))
    settings = automation_settings()
    results = await asyncio.gather(
        *(run_due_schedules(world.factory, settings, now=now) for _ in range(3))
    )
    assert sum(flow_id in fired for fired in results) == 1
    assert len(await _ticks(world, flow_id)) == 1


@pytest.mark.integration
async def test_stale_expectation_does_not_fire(world: FlowWorld) -> None:
    now = datetime.now(UTC)
    flow_id = await _schedule_flow(world, now - timedelta(minutes=1))
    async with world.factory() as session:
        ticked = await _tick_one(session, flow_id, "0 9 * * *", now - timedelta(minutes=2), now=now)
        await session.commit()
    assert ticked is False
    assert await _ticks(world, flow_id) == []


@pytest.mark.integration
async def test_disabled_or_unscheduled_flows_do_not_fire(world: FlowWorld) -> None:
    now = datetime.now(UTC)
    disabled = await _schedule_flow(world, now - timedelta(minutes=1))
    async with world.factory() as session:
        await session.execute(
            update(AutomationFlow).where(AutomationFlow.id == disabled).values(status="disabled")
        )
        await session.commit()
    unscheduled = await _schedule_flow(world, None)
    fired = await run_due_schedules(world.factory, automation_settings(), now=now)
    assert disabled not in fired and unscheduled not in fired
    assert await _ticks(world, disabled) == [] and await _ticks(world, unscheduled) == []
