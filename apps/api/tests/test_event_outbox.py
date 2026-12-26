"""業務事件寫進 outbox（#69）：文件確認、任務完成／失敗；同交易（rollback 沒有事件）；
n8n 停機不影響業務，恢復後補投。

連真的 PostgreSQL／Redis（登入、Celery eager）；模型用 FakeProvider，n8n 是測試內的 ASGI 假伺服器。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import GENERAL_USER
from app.models import EventOutbox, Specification
from jb_one_llm.testing import FakeProvider, FakeStep
from tests.conftest import ClientFactory
from tests.outbox_helpers import outbox_world
from tests.project_helpers import (
    PROJECTS,
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)
from tests.task_helpers import (
    GENERATE,
    agent_worker,
    capture_app,
    confirm_and_continue,
    contract_step,
    generation_steps,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

SPECS = "/api/v1/specifications"
# payload 只放摘要：不得出現文件內容、需求原文、模型輸出（sample_requirements 的片段）
FORBIDDEN_FRAGMENTS = ("BR-001", "借用超過", "# 產品需求", "幫我建一套設備管理系統")


@dataclass
class World:
    database_url: str
    redis_url: str
    root: Path
    app: FastAPI
    owner: Actor
    member: Actor
    project: dict[str, Any]

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    async def generate(self, fake: FakeProvider, **gateway: Any) -> dict[str, Any]:
        with agent_worker(
            fake,
            database_url=self.database_url,
            redis_url=self.redis_url,
            attachment_root=self.root,
            **gateway,
        ):
            response = await self.member.post(
                GENERATE, {"project_id": self.project_id, "request": "幫我建一套設備管理系統"}
            )
        assert response.status_code == 202, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def continue_generation(self, fake: FakeProvider, task_id: str) -> None:
        """確認六份文件並 continue（#86），跑完 Metadata 階段與部署，父任務才會 succeeded。"""
        with agent_worker(
            fake,
            database_url=self.database_url,
            redis_url=self.redis_url,
            attachment_root=self.root,
        ):
            await confirm_and_continue(self.owner, task_id)

    async def prd_id(self) -> str:
        response = await self.member.get(f"{PROJECTS}/{self.project_id}/specifications", type="prd")
        [spec] = response.json()["data"]
        return str(spec["id"])

    async def outbox(self, **filters: Any) -> list[EventOutbox]:
        engine = create_async_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                stmt = select(EventOutbox).where(
                    EventOutbox.project_id == uuid.UUID(self.project_id)
                )
                for key, value in filters.items():
                    stmt = stmt.where(getattr(EventOutbox, key) == value)
                rows = (await conn.execute(stmt.order_by(EventOutbox.occurred_at))).all()
                return [EventOutbox(**row._mapping) for row in rows]
        finally:
            await engine.dispose()


@pytest.fixture
async def world(
    migrated_database: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = migrated_database
    dept = await create_department(db)
    apps: list[FastAPI] = []
    async with make_auth_client(configure=capture_app(apps), attachment_root=str(tmp_path)) as c:
        owner = await sign_in(c, await create_user_in(db, dept, GENERAL_USER))
        member = await sign_in(c, await create_user_in(db, dept, GENERAL_USER))
        project = await make_project(owner, "事件專案")
        assert (await add_member(owner, str(project["id"]), member.account)).status_code == 201
        yield World(db, redis_url, tmp_path, apps[0], owner, member, project)


def _assert_summary_only(payload: dict[str, Any]) -> None:
    dumped = json.dumps(payload, ensure_ascii=False)
    for fragment in FORBIDDEN_FRAGMENTS:
        assert fragment not in dumped, fragment


async def test_task_completed_and_spec_confirmed_events(world: World) -> None:
    fake = FakeProvider([submit_step(), summary_step(), *generation_steps(), contract_step()])
    data = await world.generate(fake)
    task_id = data["task_id"]
    # 需求分析完成後停在確認文件閘門（#86）：任務還沒結束，不發 agent_task.completed
    assert data["task"]["status"] == "waiting_user"
    assert await world.outbox(event_type="agent_task.completed") == []

    # 確認文件：n8n 沒有在跑（沒有任何投遞程序）也照常成功，事件留在 outbox
    prd = await world.prd_id()
    response = await world.owner.post(f"{SPECS}/{prd}/confirm", {})
    assert response.status_code == 200, response.text
    [confirmed] = await world.outbox(event_type="specification.confirmed")
    assert confirmed.status == "pending"
    assert confirmed.actor_user_id == world.owner.id
    spec = confirmed.payload["specification"]
    assert spec == {
        "id": prd,
        "document_type": "prd",
        "filename": "PRD.md",
        "version": 1,
        "status": "confirmed",
        "conversation_id": data["conversation_id"],
        "superseded_ids": [],
    }
    assert confirmed.payload["project"]["id"] == world.project_id
    _assert_summary_only(confirmed.payload)

    # 重複確認不改變狀態，也不再發事件
    assert (await world.owner.post(f"{SPECS}/{prd}/confirm", {})).status_code == 200
    assert len(await world.outbox(event_type="specification.confirmed")) == 1

    # 投遞程序上線後補投（假 n8n）
    async with outbox_world(world.database_url) as delivery:
        # outbox_world 會清空 outbox：重新確認另一份文件產生新事件
        srs = (
            await world.member.get(f"{PROJECTS}/{world.project_id}/specifications", type="srs")
        ).json()["data"][0]["id"]
        assert (await world.owner.post(f"{SPECS}/{srs}/confirm", {})).status_code == 200
        delivery.clock.advance(60)  # 假時鐘從 fixture 建立時起算，事件是之後才寫的
        report = await delivery.make().dispatch_once()
        assert report.delivered == 1
        [received] = delivery.n8n.received
        body = json.loads(received.body)
        assert body["event_type"] == "specification.confirmed"
        assert body["data"]["specification"]["id"] == srs
        assert body["project_id"] == world.project_id
        assert body["actor_user_id"] == str(world.owner.id)

    # 確認其餘文件並 continue：整次生成跑完（Metadata 階段、部署）才發 agent_task.completed
    await world.continue_generation(fake, task_id)
    [completed] = await world.outbox(event_type="agent_task.completed")
    assert completed.status == "pending" and completed.attempts == 0
    assert completed.actor_user_id == world.member.id
    task = completed.payload["task"]
    assert task["id"] == task_id and task["status"] == "succeeded"
    assert task["name"] == "AI 生成" and task["completed_at"]
    assert {"stage": "requirement", "status": "succeeded"} in task["stages"]
    assert completed.payload["error"] is None
    assert completed.payload["project"] == {"id": world.project_id, "name": "事件專案"}
    _assert_summary_only(completed.payload)


async def test_task_failed_event_carries_only_error_codes(world: World) -> None:
    data = await world.generate(FakeProvider(default=FakeStep.error(503)), ai_max_retries=0)
    assert data["task"]["status"] == "failed"
    [failed] = await world.outbox(event_type="agent_task.failed")
    assert failed.payload["task"]["id"] == data["task_id"]
    assert failed.payload["error"] == {
        "code": "provider_unavailable",
        "stage": "requirement",
        "detail_code": "AI_PROVIDER_UNAVAILABLE",
    }
    assert "message" not in failed.payload["error"]
    assert await world.outbox(event_type="agent_task.completed") == []


async def test_confirm_rollback_leaves_no_event(world: World) -> None:
    """commit 時才失敗（deferred constraint trigger）：確認與事件一起 rollback。"""
    await world.generate(FakeProvider([submit_step(), summary_step(), contract_step()]))
    prd = await world.prd_id()
    suffix = uuid.uuid4().hex[:8]
    function, trigger = f"test_reject_confirm_{suffix}", f"test_reject_confirm_{suffix}"
    engine = create_async_engine(world.database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS "
                    "$$ BEGIN RAISE EXCEPTION 'test: reject confirm at commit'; END $$"
                )
            )
            await conn.execute(
                text(
                    f"CREATE CONSTRAINT TRIGGER {trigger} AFTER UPDATE ON specifications "
                    "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
                    f"WHEN (NEW.id = '{prd}'::uuid) EXECUTE FUNCTION {function}()"
                )
            )
        response = await world.owner.post(f"{SPECS}/{prd}/confirm", {})
        assert response.status_code == 500
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP TRIGGER IF EXISTS {trigger} ON specifications"))
            await conn.execute(text(f"DROP FUNCTION IF EXISTS {function}()"))
        await engine.dispose()

    assert await world.outbox(event_type="specification.confirmed") == []
    engine = create_async_engine(world.database_url)
    try:
        async with engine.connect() as conn:
            status = await conn.scalar(
                select(Specification.status).where(Specification.id == uuid.UUID(prd))
            )
    finally:
        await engine.dispose()
    assert status == "draft"

    # 拿掉 trigger 後再確認：成功且只有一筆事件
    assert (await world.owner.post(f"{SPECS}/{prd}/confirm", {})).status_code == 200
    assert len(await world.outbox(event_type="specification.confirmed")) == 1


async def test_queue_unavailable_failure_emits_task_failed(world: World) -> None:
    """佇列無法使用時任務直接轉 failed（不經 worker），也要有 agent_task.failed。"""

    def broken(task_id: uuid.UUID) -> None:
        raise ConnectionError("broker down")

    world.app.state.enqueue_agent_task = broken
    try:
        response = await world.member.post(
            GENERATE, {"project_id": world.project_id, "request": "幫我建一套設備管理系統"}
        )
    finally:
        del world.app.state.enqueue_agent_task
    assert response.status_code == 503
    [failed] = await world.outbox(event_type="agent_task.failed")
    assert failed.payload["error"]["code"] == "queue_unavailable"
    assert failed.payload["error"]["detail_code"] == "AI_QUEUE_UNAVAILABLE"
    assert failed.actor_user_id == world.member.id


async def test_continue_queue_unavailable_emits_task_failed(world: World) -> None:
    """continue（#86）交付佇列失敗時父任務轉 failed，也要有 agent_task.failed。"""
    fake = FakeProvider([submit_step(), summary_step()])
    data = await world.generate(fake)
    task_id = data["task_id"]
    assert data["task"]["status"] == "waiting_user"
    task = await world.owner.get(f"/api/v1/ai/tasks/{task_id}")
    for document in task.json()["data"]["result"]["documents"]:
        response = await world.owner.post(f"{SPECS}/{document['id']}/confirm", {})
        assert response.status_code == 200, response.text

    def broken(task_id: uuid.UUID) -> None:
        raise ConnectionError("broker down")

    world.app.state.enqueue_agent_task = broken
    try:
        response = await world.owner.post(f"/api/v1/ai/tasks/{task_id}/continue", {})
    finally:
        del world.app.state.enqueue_agent_task
    assert response.status_code == 503, response.text
    [failed] = await world.outbox(event_type="agent_task.failed")
    assert failed.payload["task"]["id"] == task_id
    assert failed.payload["error"]["detail_code"] == "AI_QUEUE_UNAVAILABLE"
    assert failed.actor_user_id == world.member.id
