"""確認文件閘門的 continue 端點與閘門期間的回覆（#86）。

連真的 PostgreSQL／Redis。任務樹用 `POST /ai/generate`（佇列換成空函式，任務停在 queued）建出，
再直接改資料庫成「需求分析已完成、父任務 waiting_user＋confirm_documents」的狀態；worker 部分
（真的跑完閘門與 Metadata 階段）由 `test_generation_flow.py` 涵蓋。

身分：owner（專案 Owner，不是發起人）、member（發起人，一般成員）、other（一般成員，不是發起人）、
outsider（非成員，看不到專案）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import GENERAL_USER
from app.models import (
    Agent,
    AgentExecution,
    AgentTask,
    AuditLog,
    Conversation,
    Message,
    Project,
    Specification,
)
from jb_one_agents.orchestrator import CONTINUE_INPUT_KEY, DOCUMENTS_WAITING_REASON
from tests.conftest import ClientFactory
from tests.project_helpers import (
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)
from tests.task_helpers import GENERATE, TASKS, capture_app

pytestmark = pytest.mark.integration

_MARKDOWN_TYPES = ("prd", "srs", "user_stories", "acceptance_criteria", "business_rules")
_GENERATION_AGENTS = ("A03", "A04", "A05", "A08")


@dataclass
class World:
    database_url: str
    app: FastAPI
    owner: Actor
    member: Actor
    other: Actor
    outsider: Actor
    project: dict[str, Any]
    enqueued: list[uuid.UUID]

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    async def rows(self, stmt: Any) -> list[Any]:
        engine = create_async_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                return list((await conn.execute(stmt)).all())
        finally:
            await engine.dispose()

    async def execute(self, *stmts: Any) -> None:
        engine = create_async_engine(self.database_url)
        try:
            async with engine.begin() as conn:
                for stmt in stmts:
                    await conn.execute(stmt)
        finally:
            await engine.dispose()

    async def gate_task(self, *, confirmed: int = 6) -> dict[str, Any]:
        """建出任務樹，並改成停在確認文件閘門：六份文件前 `confirmed` 份已確認。"""
        self.app.state.enqueue_agent_task = lambda task_id: None
        response = await self.member.post(
            GENERATE, {"project_id": self.project_id, "request": "幫我建一套設備借用系統"}
        )
        assert response.status_code == 202, response.text
        data = response.json()["data"]
        task_id = uuid.UUID(data["task_id"])
        conversation_id = uuid.UUID(data["conversation_id"])
        documents: list[dict[str, Any]] = []
        for index, document_type in enumerate((*_MARKDOWN_TYPES, "structured")):
            structured = document_type == "structured"
            spec = Specification(
                project_id=uuid.UUID(self.project_id),
                conversation_id=conversation_id,
                source_task_id=task_id,
                document_type=document_type,
                content=None if structured else f"# {document_type}",
                structured={"entities": []} if structured else None,
                version=1,
                status="confirmed" if index < confirmed else "draft",
            )
            documents.append({"obj": spec, "type": document_type})
        engine = create_async_engine(self.database_url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                session.add_all(d["obj"] for d in documents)
                await session.commit()
                ids = [
                    {"id": str(d["obj"].id), "document_type": d["type"], "version": 1}
                    for d in documents
                ]
        finally:
            await engine.dispose()
        await self.execute(
            update(AgentTask)
            .where(AgentTask.id == task_id)
            .values(
                status="waiting_user",
                result={
                    "waiting_reason": DOCUMENTS_WAITING_REASON,
                    "waiting_stage": "requirement",
                    "documents_version": 1,
                    "documents": ids,
                },
            ),
            update(AgentTask)
            .where(AgentTask.parent_task_id == task_id, AgentTask.stage == "requirement")
            .values(status="succeeded", result={"summary": "需求文件 v1"}),
            update(Conversation).where(Conversation.id == conversation_id).values(status="open"),
        )
        self.app.state.enqueue_agent_task = self.enqueued.append
        return {"task_id": str(task_id), "conversation_id": str(conversation_id)}

    async def task_row(self, task_id: uuid.UUID | str) -> AgentTask:
        engine = create_async_engine(self.database_url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                task = await session.get(AgentTask, uuid.UUID(str(task_id)))
                assert task is not None
                return task
        finally:
            await engine.dispose()

    async def parent(self, task_id: str) -> AgentTask:
        return await self.task_row(task_id)

    async def continue_(self, actor: Actor, task_id: str) -> Any:
        return await actor.post(f"{TASKS}/{task_id}/continue", {})


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = migrated_database
    dept = await create_department(db)
    apps: list[FastAPI] = []
    async with make_auth_client(configure=capture_app(apps), attachment_root=str(tmp_path)) as c:
        owner = await sign_in(c, await create_user_in(db, dept, GENERAL_USER))
        member = await sign_in(c, await create_user_in(db, dept, GENERAL_USER))
        other = await sign_in(c, await create_user_in(db, dept, GENERAL_USER))
        outsider = await sign_in(c, await create_user_in(db, dept, GENERAL_USER))
        project = await make_project(owner, "設備借用專案")
        for actor in (member, other):
            assert (await add_member(owner, str(project["id"]), actor.account)).status_code == 201
        yield World(db, apps[0], owner, member, other, outsider, project, [])


@pytest.fixture(autouse=True)
async def _restore_agents(migrated_database: str) -> AsyncIterator[None]:
    yield
    engine = create_async_engine(migrated_database)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(Agent).where(Agent.code.in_(_GENERATION_AGENTS)).values(status="enabled")
            )
    finally:
        await engine.dispose()


# ---- 狀態與文件檢查（409）----


@pytest.mark.parametrize("status", ["running", "succeeded", "queued"])
async def test_continue_rejects_task_not_waiting_user(world: World, status: str) -> None:
    task = await world.gate_task()
    await world.execute(
        update(AgentTask).where(AgentTask.id == uuid.UUID(task["task_id"])).values(status=status)
    )
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "任務目前不在等待確認文件"
    assert world.enqueued == []


async def test_continue_rejects_waiting_for_contract(world: World) -> None:
    task = await world.gate_task()
    await world.execute(
        update(AgentTask)
        .where(AgentTask.id == uuid.UUID(task["task_id"]))
        .values(result={"waiting_reason": "confirm_contract"})
    )
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "任務目前不在等待確認文件"


@pytest.mark.parametrize("confirmed", [0, 4])
async def test_continue_requires_all_documents_confirmed(world: World, confirmed: int) -> None:
    task = await world.gate_task(confirmed=confirmed)
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 409
    message = response.json()["error"]["message"]
    assert message == f"請先確認需求文件 v1 的 6 份文件（已確認 {confirmed}/6）"
    assert world.enqueued == []
    assert (await world.parent(task["task_id"])).status == "waiting_user"


async def test_continue_rejects_while_documents_are_regenerating(world: World) -> None:
    """閘門期間回覆了修改意見、需求分析正在重產：舊版文件確認了也不能 continue。"""
    task = await world.gate_task()
    await world.execute(
        update(AgentTask)
        .where(
            AgentTask.parent_task_id == uuid.UUID(task["task_id"]),
            AgentTask.stage == "requirement",
        )
        .values(status="queued", result=None)
    )
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 409
    assert "新版需求文件" in response.json()["error"]["message"]
    assert world.enqueued == []


async def test_continue_rejects_archived_project(world: World) -> None:
    task = await world.gate_task()
    await world.execute(
        update(Project).where(Project.id == uuid.UUID(world.project_id)).values(status="archived")
    )
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 409
    assert world.enqueued == []


async def test_continue_rejects_when_generation_agent_disabled(world: World) -> None:
    task = await world.gate_task()
    await world.execute(update(Agent).where(Agent.code == "A04").values(status="disabled"))
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "UI 生成 Agent 目前停用，請聯絡資訊中心"
    assert world.enqueued == []


# ---- 權限 ----


async def test_continue_forbidden_for_plain_member(world: World) -> None:
    task = await world.gate_task()
    response = await world.continue_(world.other, task["task_id"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert "專案 Owner 或任務發起人" in response.json()["error"]["message"]
    assert world.enqueued == []


async def test_continue_hidden_from_non_member(world: World) -> None:
    task = await world.gate_task()
    assert (await world.continue_(world.outsider, task["task_id"])).status_code == 404
    assert (await world.continue_(world.member, str(uuid.uuid4()))).status_code == 404


async def test_continue_by_initiator_who_is_not_owner(world: World) -> None:
    task = await world.gate_task()
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 202, response.text
    assert response.json()["data"]["status"] == "queued"


async def test_continue_by_owner_who_is_not_initiator(world: World) -> None:
    task = await world.gate_task()
    response = await world.continue_(world.owner, task["task_id"])
    assert response.status_code == 202, response.text


# ---- 成功 ----


async def test_continue_transitions_task_and_enqueues_once(world: World) -> None:
    task = await world.gate_task()
    task_id = task["task_id"]
    response = await world.continue_(world.owner, task_id)
    assert response.status_code == 202, response.text
    body = response.json()["data"]
    assert body["status"] == "queued"
    assert body["result"]["generation_status"] == "continued"
    assert "waiting_reason" not in body["result"]

    parent = await world.parent(task_id)
    assert parent.status == "queued"
    marker = parent.input[CONTINUE_INPUT_KEY]
    assert marker["by"] == str(world.owner.id) and marker["documents_version"] == 1
    assert marker["at"]
    assert world.enqueued == [uuid.UUID(task_id)]

    [message] = await world.rows(
        select(Message.content).where(
            Message.task_id == uuid.UUID(task_id), Message.role == "system"
        )
    )
    assert "開始生成應用（依需求文件 v1）" in message.content
    [audit] = await world.rows(
        select(AuditLog.details).where(
            AuditLog.action == "ai.task.continue", AuditLog.resource_id == task_id
        )
    )
    assert audit.details["documents_version"] == 1
    assert audit.details["project_id"] == world.project_id

    # 已經 continue：再按一次不在等待狀態
    again = await world.continue_(world.owner, task_id)
    assert again.status_code == 409
    assert len(world.enqueued) == 1


async def test_continue_queue_failure_marks_task_failed(world: World) -> None:
    task = await world.gate_task()

    def broken(task_id: uuid.UUID) -> None:
        raise RuntimeError("redis down")

    world.app.state.enqueue_agent_task = broken
    response = await world.continue_(world.member, task["task_id"])
    assert response.status_code == 503
    parent = await world.parent(task["task_id"])
    assert parent.status == "failed"
    assert parent.error is not None and parent.error["code"] == "queue_unavailable"
    assert "重新執行" in response.json()["error"]["message"]
    # 任務已 failed、閘門按鈕不在了：照訊息按「重新執行」，continue 的標記保留，直接接續生成
    assert parent.input is not None and parent.input.get(CONTINUE_INPUT_KEY)
    world.app.state.enqueue_agent_task = world.enqueued.append
    retried = await world.member.post(f"{TASKS}/{task['task_id']}/retry", {})
    assert retried.status_code in (200, 202), retried.text
    assert world.enqueued == [uuid.UUID(task["task_id"])]
    assert (await world.parent(task["task_id"])).status == "queued"


# ---- 閘門期間的回覆＝修改需求 ----


async def test_reply_at_gate_requeues_requirement_stage(world: World) -> None:
    task = await world.gate_task()
    task_id = uuid.UUID(task["task_id"])
    [requirement] = await world.rows(
        select(AgentTask.id).where(
            AgentTask.parent_task_id == task_id, AgentTask.stage == "requirement"
        )
    )
    await world.execute(
        insert(AgentExecution).values(
            task_id=requirement.id,
            attempt=2,
            agent_code="A02",
            engine_version="test",
            status="succeeded",
            log=[],
        )
    )
    response = await world.member.post(
        f"/api/v1/conversations/{task['conversation_id']}/messages",
        {"content": "把借用期限改成最長 7 天"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["data"]["task_id"] == str(task_id)

    stage = await world.task_row(requirement.id)
    assert stage.status == "queued"
    assert stage.result is None
    assert stage.input["budget_from_attempt"] == 3
    parent = await world.parent(str(task_id))
    assert parent.status == "waiting_user"  # worker 接手時才轉 running
    assert world.enqueued == [task_id]
