"""任務取消／重試／接管、Token 預算與逾時、併發排隊、每月上限（#29）。

連真的 PostgreSQL／Redis；模型一律用 FakeProvider。需要「執行中」的任務時，用背景執行緒跑 worker
（`BackgroundWorker`），`POST /ai/generate` 先回 queued，測試再趁假 Provider 延遲時操作。

身分：member（發起人）、owner（專案擁有者，不是發起人）、outsider（非成員）、auditor（看得到、
沒有 ai.tasks.manage）、admin（IT Admin，有 ai.tasks.manage）。
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from app.models import Agent, AgentExecution, AgentTask, AuditLog, Conversation, Message
from jb_one_llm import MonthlyUsage
from jb_one_llm.testing import FakeProvider, FakeStep, InMemoryCallLogStore, make_test_gateway
from jb_one_worker.concurrency import release_and_dispatch
from jb_one_worker.runtime import open_resources
from jb_one_worker.tasks import run_agent_task
from tests.conftest import ClientFactory
from tests.project_helpers import (
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)
from tests.task_helpers import (
    GENERATE,
    TASKS,
    TICKET,
    SseEvent,
    agent_worker,
    capture_app,
    confirm_and_continue,
    contract_step,
    generation_steps,
    open_sse,
    parse_sse,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration


@dataclass
class World:
    database_url: str
    redis_url: str
    root: Path
    app: FastAPI
    owner: Actor
    member: Actor
    outsider: Actor
    auditor: Actor
    admin: Actor
    project: dict[str, Any]

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    async def generate(self, actor: Actor | None = None, **body: Any) -> Any:
        payload = {"project_id": self.project_id, "request": "幫我建一套設備管理系統", **body}
        return await (actor or self.member).post(GENERATE, payload)

    async def control(self, actor: Actor, task_id: str, action: str) -> Any:
        return await actor.post(f"{TASKS}/{task_id}/{action}", {})

    async def task(self, task_id: str) -> dict[str, Any]:
        response = await self.member.get(f"{TASKS}/{task_id}")
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def events(self, task_id: str) -> list[SseEvent]:
        ticket = (await self.member.post(TICKET, {"project_id": self.project_id})).json()
        response = await self.member.client.get(
            f"{TASKS}/{task_id}/events", params={"ticket": ticket["data"]["ticket"]}
        )
        assert response.status_code == 200
        return parse_sse(response.text)

    def worker(self, fake: FakeProvider, **settings: Any) -> Any:
        return agent_worker(
            fake,
            database_url=self.database_url,
            redis_url=self.redis_url,
            attachment_root=self.root,
            **settings,
        )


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
        outsider = await sign_in(c, await create_user_in(db, dept, GENERAL_USER))
        auditor = await sign_in(c, await create_user_in(db, dept, AUDITOR))
        admin = await sign_in(c, await create_user_in(db, dept, IT_ADMIN))
        project = await make_project(owner, "設備管理專案")
        assert (await add_member(owner, str(project["id"]), member.account)).status_code == 201
        yield World(
            db, redis_url, tmp_path, apps[0], owner, member, outsider, auditor, admin, project
        )


async def _rows(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(stmt)).all())
    finally:
        await engine.dispose()


async def _execute(database_url: str, stmt: Any) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(stmt)
    finally:
        await engine.dispose()


async def _audit(world: World, action: str, task_id: str) -> list[Any]:
    return await _rows(
        world.database_url,
        select(AuditLog.user_id, AuditLog.details).where(
            AuditLog.action == action, AuditLog.resource_id == task_id
        ),
    )


async def _messages(world: World, conversation_id: str) -> list[dict[str, Any]]:
    response = await world.member.get(f"/api/v1/conversations/{conversation_id}/messages")
    data: list[dict[str, Any]] = response.json()["data"]
    return data


def _parent_statuses(events: list[SseEvent]) -> list[str]:
    return [
        e.data["payload"]["status"]
        for e in events
        if e.event == "task.status" and e.data["payload"]["parent_task_id"] is None
    ]


@dataclass
class BackgroundWorker:
    """`app.state.enqueue_agent_task` 的替身：在背景執行緒執行 worker，generate 立刻回應。"""

    threads: list[threading.Thread] = field(default_factory=list)

    def __call__(self, task_id: uuid.UUID) -> None:
        thread = threading.Thread(target=run_agent_task, args=(str(task_id),), daemon=True)
        thread.start()
        self.threads.append(thread)

    async def join(self) -> None:
        for thread in self.threads:
            await asyncio.to_thread(thread.join, 20)
            assert not thread.is_alive()


async def _until(predicate: Callable[[], bool], seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "等待逾時"
        await asyncio.sleep(0.02)


# 第一次呼叫故意不交 submit_requirements（延遲 1.5 秒），Agent 會再呼叫一次；
# 測試趁第一次呼叫還在跑時取消／接管，第二次呼叫就不應該發生。
def _slow_script() -> FakeProvider:
    return FakeProvider([FakeStep.reply("我先整理一下需求", delay_seconds=1.5), submit_step()])


# ---- 取消 ----


async def test_cancel_running_task_stops_provider_calls(world: World) -> None:
    fake = _slow_script()
    background = BackgroundWorker()
    world.app.state.enqueue_agent_task = background
    with world.worker(fake):
        created = await world.generate()
        assert created.status_code == 202, created.text
        data = created.json()["data"]
        task_id = data["task_id"]
        await _until(lambda: fake.calls == 1)

        # 看不到 404；看得到但不是發起人、沒有 ai.tasks.manage 403（專案擁有者也一樣）
        assert (await world.control(world.outsider, task_id, "cancel")).status_code == 404
        assert (await world.control(world.auditor, task_id, "cancel")).status_code == 403
        forbidden = await world.control(world.owner, task_id, "cancel")
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "FORBIDDEN"

        response = await world.control(world.member, task_id, "cancel")
        assert response.status_code == 202, response.text
        assert response.json()["data"]["cancel_requested"] is True
        await background.join()

    task = await world.task(task_id)
    assert task["status"] == "cancelled"
    assert task["children"][0]["status"] == "cancelled"
    assert fake.calls == 1  # 取消後不再呼叫 Provider
    assert _parent_statuses(await world.events(task_id))[-1] == "cancelled"

    messages = await _messages(world, data["conversation_id"])
    assert (messages[-1]["role"], messages[-1]["content"]) == ("system", "任務已取消")
    [conversation] = await _rows(
        world.database_url,
        select(Conversation.status).where(Conversation.id == uuid.UUID(data["conversation_id"])),
    )
    assert conversation.status == "open"
    [execution] = await _rows(
        world.database_url,
        select(AgentExecution.status).where(
            AgentExecution.task_id == uuid.UUID(task["children"][0]["id"])
        ),
    )
    assert execution.status == "cancelled"
    [audit] = await _audit(world, "ai.task.cancel", task_id)
    assert audit.user_id == world.member.id
    assert audit.details["previous_status"] == "running"
    assert audit.details["as_manager"] is False

    # 已結束的任務不能再取消
    assert (await world.control(world.member, task_id, "cancel")).status_code == 409


async def test_cancel_queued_task_directly_and_by_manager(world: World) -> None:
    world.app.state.enqueue_agent_task = lambda task_id: None  # 停在 queued，不進 worker
    first = (await world.generate()).json()["data"]
    response = await world.control(world.member, first["task_id"], "cancel")
    assert response.status_code == 202, response.text
    task = response.json()["data"]
    assert task["status"] == "cancelled"
    # 7 個階段（#52）都還在 queued，全部轉 cancelled
    assert {c["status"] for c in task["children"]} == {"cancelled"}
    messages = await _messages(world, first["conversation_id"])
    assert messages[-1]["content"] == "任務已取消"
    assert _parent_statuses(await world.events(first["task_id"])) == ["queued", "cancelled"]

    # 管理者可以取消別人的任務（用子任務 id 也行）
    second = (await world.generate()).json()["data"]
    child_id = second["task"]["children"][0]["id"]
    by_admin = await world.control(world.admin, child_id, "cancel")
    assert by_admin.status_code == 202
    assert by_admin.json()["data"]["status"] == "cancelled"
    [audit] = await _audit(world, "ai.task.cancel", second["task_id"])
    assert audit.user_id == world.admin.id and audit.details["as_manager"] is True


# ---- 重新執行 ----


async def test_retry_failed_task_creates_new_execution(world: World) -> None:
    fake = FakeProvider(
        [
            FakeStep.error(503),
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
        ]
    )
    with world.worker(fake, ai_max_retries=0):
        failed = (await world.generate()).json()["data"]
        task_id = failed["task_id"]
        assert failed["task"]["status"] == "failed"
        assert failed["task"]["error"]["code"] == "provider_unavailable"

        assert (await world.control(world.outsider, task_id, "retry")).status_code == 404
        assert (await world.control(world.auditor, task_id, "retry")).status_code == 403
        response = await world.control(world.member, task_id, "retry")
        assert response.status_code == 202, response.text
        # 重新執行後需求分析成功，停在確認文件閘門（#86）；確認並 continue 後才跑完
        assert response.json()["data"]["status"] == "waiting_user"
        await confirm_and_continue(world.owner, task_id)
        task = (await world.member.get(f"/api/v1/ai/tasks/{task_id}")).json()["data"]
    assert task["status"] == "succeeded"
    assert task["retry_count"] == 1 and task["error"] is None
    child_id = uuid.UUID(task["children"][0]["id"])
    executions = await _rows(
        world.database_url,
        select(AgentExecution.attempt, AgentExecution.status)
        .where(AgentExecution.task_id == child_id)
        .order_by(AgentExecution.attempt),
    )
    assert [(e.attempt, e.status) for e in executions] == [(1, "failed"), (2, "succeeded")]
    statuses = _parent_statuses(await world.events(task_id))
    assert statuses == [
        "queued",
        "running",
        "failed",
        "queued",
        "running",
        "waiting_user",
        "queued",
        "running",
        "succeeded",
    ]
    [audit] = await _audit(world, "ai.task.retry", task_id)
    assert audit.details["retry_count"] == 1

    # 成功的任務不能重新執行
    again = await world.control(world.member, task_id, "retry")
    assert again.status_code == 409 and again.json()["error"]["code"] == "CONFLICT"


async def test_retry_limit_returns_409_with_explanation(world: World) -> None:
    fake = FakeProvider(default=FakeStep.error(503))
    with world.worker(fake, ai_max_retries=0):
        created = (await world.generate()).json()["data"]
        task_id = created["task_id"]
        max_retries = created["task"]["max_retries"]
        for attempt in range(1, max_retries + 1):
            response = await world.control(world.member, task_id, "retry")
            assert response.status_code == 202, response.text
            assert response.json()["data"]["status"] == "failed"
            assert response.json()["data"]["retry_count"] == attempt
        limit = await world.control(world.member, task_id, "retry")
    assert limit.status_code == 409
    error = limit.json()["error"]
    assert error["code"] == "AI_RETRY_LIMIT_REACHED"
    assert f"上限 {max_retries} 次" in error["message"]


# ---- 人工接管 ----


async def test_handover_requires_manage_and_stops_agent(world: World) -> None:
    fake = _slow_script()
    background = BackgroundWorker()
    world.app.state.enqueue_agent_task = background
    with world.worker(fake):
        data = (await world.generate()).json()["data"]
        task_id = data["task_id"]
        await _until(lambda: fake.calls == 1)
        # 發起人沒有 ai.tasks.manage 不能接管
        assert (await world.control(world.member, task_id, "handover")).status_code == 403
        assert (await world.control(world.auditor, task_id, "handover")).status_code == 403
        response = await world.control(world.admin, task_id, "handover")
        assert response.status_code == 202, response.text
        assert response.json()["data"]["status"] == "handed_over"
        await background.join()

    task = await world.task(task_id)
    assert task["status"] == "handed_over"
    assert task["children"][0]["status"] == "handed_over"
    assert fake.calls == 1
    messages = await _messages(world, data["conversation_id"])
    system = [m for m in messages if m["role"] == "system"]
    assert [m["content"] for m in system] == ["已由資訊中心接管"]
    assert _parent_statuses(await world.events(task_id))[-1] == "handed_over"
    [audit] = await _audit(world, "ai.task.handover", task_id)
    assert audit.user_id == world.admin.id and audit.details["previous_status"] == "running"
    assert (await world.control(world.admin, task_id, "handover")).status_code == 409


# ---- 預算與逾時 ----


async def _with_agent(world: World, code: str, **values: Any) -> dict[str, Any]:
    [row] = await _rows(
        world.database_url,
        select(Agent.token_budget, Agent.timeout_seconds).where(Agent.code == code),
    )
    await _execute(world.database_url, update(Agent).where(Agent.code == code).values(**values))
    return {"token_budget": row.token_budget, "timeout_seconds": row.timeout_seconds}


async def test_token_budget_exceeded_fails_task(world: World) -> None:
    original = await _with_agent(world, "A02", token_budget=1000)
    try:
        with world.worker(FakeProvider([submit_step()])):  # 回報 1200＋3400 Token
            response = await world.generate()
    finally:
        await _execute(
            world.database_url, update(Agent).where(Agent.code == "A02").values(**original)
        )
    task = response.json()["data"]["task"]
    assert task["status"] == "failed"
    assert task["children"][0]["budget_tokens"] == 1000
    error = task["error"]
    assert error["code"] == "budget_exceeded" and error["stage"] == "requirement"
    assert "超過預算 1000" in error["message"] and "預算" in error["suggestion"]


async def test_stage_timeout_from_agent_settings(world: World) -> None:
    original = await _with_agent(world, "A02", timeout_seconds=1)
    try:
        fake = FakeProvider([FakeStep.reply("慢慢想", delay_seconds=3)])
        with world.worker(fake):
            response = await world.generate()
    finally:
        await _execute(
            world.database_url, update(Agent).where(Agent.code == "A02").values(**original)
        )
    task = response.json()["data"]["task"]
    assert task["status"] == "failed"
    assert task["error"]["code"] == "timeout"
    assert task["error"]["detail_code"] == "AI_TASK_TIMEOUT"
    assert "1 秒" in task["error"]["message"]


# ---- 每月上限 ----


async def test_monthly_budget_rejects_generate_and_audits(world: World) -> None:
    log = InMemoryCallLogStore()
    log.baseline = MonthlyUsage(calls=10, cost_twd=Decimal(999_999))
    world.app.state.ai_gateway = make_test_gateway(call_log=log)
    response = await world.generate()
    assert response.status_code == 429
    error = response.json()["error"]
    assert error["code"] == "AI_MONTHLY_BUDGET_EXCEEDED"
    assert "本月 AI 成本已達上限" in error["message"]
    [audit] = await _rows(
        world.database_url,
        select(AuditLog.details).where(
            AuditLog.action == "ai.generate.rejected", AuditLog.user_id == world.member.id
        ),
    )
    assert audit.details["reason"] == "monthly_budget_exceeded"
    # 沒有建立任何任務
    count = await _rows(
        world.database_url, select(AgentTask.id).where(AgentTask.created_by == world.member.id)
    )
    assert count == []


async def test_monthly_budget_reached_during_task(world: World) -> None:
    fake = FakeProvider([FakeStep.reply("先想想", input_tokens=5000), submit_step()])
    with world.worker(fake, ai_monthly_budget_twd=Decimal("0.0001")):
        response = await world.generate()
    task = response.json()["data"]["task"]
    assert task["status"] == "failed"
    assert task["error"]["code"] == "monthly_budget_exceeded"
    assert task["error"]["detail_code"] == "AI_MONTHLY_BUDGET_EXCEEDED"


# ---- 併發排隊 ----


async def test_eleventh_task_queues_then_starts_when_slot_frees(world: World) -> None:
    prefix = f"jb-one-test:tasks:{uuid.uuid4().hex}"
    running_key = f"{prefix}:running"

    # 前 10 個任務：直接標成執行中並佔住 Redis 名額（模擬 10 個 worker 正在跑）
    world.app.state.enqueue_agent_task = lambda task_id: None
    first_ten = [(await world.generate()).json()["data"]["task_id"] for _ in range(10)]
    ids = [uuid.UUID(t) for t in first_ten]
    await _execute(
        world.database_url,
        update(AgentTask).where(AgentTask.id.in_(ids)).values(status="running"),
    )
    redis = Redis.from_url(world.redis_url, decode_responses=True)
    await redis.zadd(running_key, {t: time.time() + 3600 for t in first_ten})
    del world.app.state.enqueue_agent_task  # 之後走 Celery（eager）

    ticket = (await world.member.post(TICKET, {"project_id": world.project_id})).json()
    stream = await open_sse(
        world.app, f"/api/v1/projects/{world.project_id}/events?ticket={ticket['data']['ticket']}"
    )
    try:
        fake = FakeProvider([submit_step(), summary_step(), *generation_steps(), contract_step()])
        with world.worker(fake, task_key_prefix=prefix):
            eleventh = (await world.generate()).json()["data"]
            eleventh_id = eleventh["task_id"]
            assert eleventh["task"]["status"] == "queued"
            assert eleventh["task"]["result"]["queue_position"] == 1
            assert fake.calls == 0
            assert await redis.zcard(running_key) == 10

            # 第 1 個任務完成：釋放名額 → 排隊的任務自動開始
            await _execute(
                world.database_url,
                update(AgentTask).where(AgentTask.id == ids[0]).values(status="succeeded"),
            )
            async with open_resources() as resources:
                await release_and_dispatch(resources, ids[0])

            def reached(status: str) -> Callable[[list[SseEvent]], bool]:
                def done(evs: list[SseEvent]) -> bool:
                    return any(
                        e.event == "task.status"
                        and e.data["task_id"] == eleventh_id
                        and e.data["payload"]["status"] == status
                        for e in evs
                    )

                return done

            # 名額空出後開始跑，需求分析完成就停在確認文件閘門（#86）
            await stream.wait_for(reached("waiting_user"))
            assert fake.calls == 2
            await confirm_and_continue(world.owner, eleventh_id)
            events = await stream.wait_for(reached("succeeded"))
    finally:
        await stream.close()
        await redis.delete(running_key)
        await redis.aclose()
        await _execute(
            world.database_url,
            update(AgentTask).where(AgentTask.id.in_(ids[1:])).values(status="cancelled"),
        )

    mine = [
        e.data["payload"]
        for e in events
        if e.event == "task.status" and e.data["task_id"] == eleventh_id
    ]
    assert [(p["status"], p["queue_position"]) for p in mine] == [
        ("queued", None),
        ("queued", 1),
        ("running", None),
        ("waiting_user", None),
        ("queued", None),
        ("running", None),
        ("succeeded", None),
    ]
    task = await world.task(eleventh_id)
    assert task["status"] == "succeeded" and "queue_position" not in task["result"]
    # 產生文件＋更新專案摘要（#28）＋四個 DSL 階段（#86）＋架構設計（#52）
    assert fake.calls == 7
    agent_messages = await _rows(
        world.database_url,
        select(Message.role).where(Message.task_id == uuid.UUID(eleventh_id)),
    )
    # 需求、需求分析摘要、閘門與 continue 的系統訊息（#86）、發布摘要（A11）、架構設計摘要（#52）、
    # QA 通過（A09，P5-b1 #75）
    assert sorted(m.role for m in agent_messages) == [
        "agent",
        "agent",
        "agent",
        "agent",
        "system",
        "system",
        "user",
    ]
