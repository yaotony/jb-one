"""QA 執行結束的站內通知與 `qa.completed` 平台事件（#152）。"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import GENERAL_USER
from app.models import EventOutbox, Notification
from app.services.events import EVENT_TYPES
from app.services.notification_preferences import NOTIFIABLE_EVENT_TYPES
from app.services.notification_render import event_content
from jb_one_agents.agents.qa import CaseOutcome, TestCaseSpec
from jb_one_worker.qa_runs import override_qa_settings, run_qa_run
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, add_member, sign_in
from tests.qa_helpers import QaWorld, qa_world
from tests.runtime_helpers import RuntimeDb, runtime_db

__all__ = ["runtime_db"]

CASE_DETAIL = "案例內容不可外流-9f3a"


@dataclass
class _Outcome:
    notifications: list[Notification]
    events: list[EventOutbox]


async def _member(world: QaWorld) -> Actor:
    account = await create_user(world.db.database_url, roles=(GENERAL_USER,))
    assert (await add_member(world.owner, world.project["id"], account)).status_code == 201
    return await sign_in(world.owner.client, account)


async def _collect(world: QaWorld, user: Actor) -> _Outcome:
    engine = create_async_engine(world.db.database_url)
    try:
        async with AsyncSession(engine) as session:
            notifications = await session.scalars(
                select(Notification).where(
                    Notification.user_id == user.id, Notification.category == "qa"
                )
            )
            events = await session.scalars(
                select(EventOutbox).where(
                    EventOutbox.event_type == "qa.completed",
                    EventOutbox.project_id == uuid.UUID(world.project["id"]),
                )
            )
            return _Outcome(list(notifications.all()), list(events.all()))
    finally:
        await engine.dispose()


async def _run_with_status(world: QaWorld, qa_run_id: uuid.UUID, status: str) -> None:
    async def executor(_spec: TestCaseSpec) -> CaseOutcome:
        return CaseOutcome("passed" if status == "passed" else "failed", CASE_DETAIL)

    with world.worker(), override_qa_settings(world.qa_settings(), case_executor=executor):
        await run_qa_run(qa_run_id)


@pytest.mark.integration
async def test_failed_run_notifies_triggerer_and_owner_and_emits_event(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        member = await _member(world)
        qa_run_id = await world.start(member)
        await _run_with_status(world, qa_run_id, "failed")

        for actor in (member, world.owner):
            outcome = await _collect(world, actor)
            [notification] = outcome.notifications
            assert "QA 未通過" in notification.title
            assert notification.link is not None and str(qa_run_id) in notification.link
            assert CASE_DETAIL not in f"{notification.title}{notification.body}"

        [event] = (await _collect(world, member)).events
        assert event.actor_user_id == member.id
        assert event.payload["qa_run"] == {"id": str(qa_run_id), "status": "failed"}
        assert event.payload["application"]["id"] == str(world.application_id)
        assert event.payload["version"]["id"] == str(world.version_id)
        for counts in event.payload["by_type"].values():
            assert set(counts) == {"total", "passed", "failed"}
            assert counts["failed"] == counts["total"] > 0
        serialized = json.dumps(event.payload, ensure_ascii=False)
        assert CASE_DETAIL not in serialized and "failed_cases" not in serialized
        assert "需求單" not in serialized  # 案例標題


@pytest.mark.integration
async def test_passed_run_emits_event_without_notification(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        member = await _member(world)
        await _run_with_status(world, await world.start(member), "passed")

        for actor in (member, world.owner):
            assert (await _collect(world, actor)).notifications == []
        [event] = (await _collect(world, member)).events
        assert event.payload["qa_run"]["status"] == "passed"


@pytest.mark.integration
async def test_environment_error_notifies_owner_once(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(refuse), base_url="http://runtime")

    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        # 觸發者就是 Owner：只收到一則
        await world.run(await world.start(), client_factory=factory)
        outcome = await _collect(world, world.owner)
        [notification] = outcome.notifications
        assert "QA 執行錯誤" in notification.title
        [event] = outcome.events
        assert event.payload["qa_run"]["status"] == "error"


def test_qa_event_is_registered_and_renders_run_link() -> None:
    assert "qa.completed" in EVENT_TYPES and "qa.completed" in NOTIFIABLE_EVENT_TYPES
    content = event_content(
        {
            "event_type": "qa.completed",
            "project_id": "p-1",
            "data": {
                "application": {"id": "a-1", "name": "請假系統"},
                "version": {"version": 7},
                "qa_run": {"id": "r-1", "status": "failed"},
                "by_type": {"api": {"total": 4, "passed": 3, "failed": 1}},
                "project": {"name": "請假專案"},
            },
        },
        link_base="https://jb-one.example",
    )
    values = {h.label: h.value for h in content.highlights}
    assert values["版本"] == "v7" and values["結果"] == "失敗"
    assert values["通過案例"] == "3／4"
    assert content.link == "https://jb-one.example/applications/a-1?tab=tests&run=r-1"

    limited = event_content(
        {"event_type": "qa.completed", "data": {"project": {"name": "請假專案"}}},
        link_base="https://jb-one.example",
    )
    assert limited.limited is True and limited.link == "https://jb-one.example/"
