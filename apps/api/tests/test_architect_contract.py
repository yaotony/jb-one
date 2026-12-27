"""Architect Agent（A03）與服務合約確認流程（P4-d #52）。

連真的 PostgreSQL／Redis；模型一律用 FakeProvider；Celery 用 eager 模式（同一個請求內跑完），
取消測試用背景執行緒跑 worker。身分：owner（專案 Owner 成員，General User）、member（專案成員）、
outsider（非成員）、auditor、admin（IT Admin，具 contracts.confirm）、po_member（平台角色是
Project Owner、但在這個專案只是一般成員）。
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN, PROJECT_OWNER
from app.models import (
    Agent,
    AgentTask,
    AuditLog,
    Conversation,
    EventOutbox,
    Specification,
    TaskEvent,
)
from jb_one_agents.agents.architect.contract import parse_service_contract
from jb_one_agents.testing import sample_api_service, sample_page_service
from jb_one_codegen import MANIFEST_FILENAME, render_repo
from jb_one_llm.agents_catalog import AGENTS_BY_CODE
from jb_one_llm.testing import FakeProvider, FakeStep
from jb_one_worker.tasks import run_agent_task
from tests.conftest import ClientFactory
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
    TASKS,
    SseEvent,
    agent_worker,
    automation_none_step,
    capture_app,
    confirm_and_continue,
    contract_step,
    generation_steps,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

SPECS = "/api/v1/specifications"
CODE_STAGES = ["database", "backend", "frontend", "build", "deployment"]
REQUEST = "幫我建工時管理系統，每週自動依規則計算各部門工時並產出可下載的 Excel"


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
    po_member: Actor
    project: dict[str, Any]

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    def worker(self, fake: FakeProvider, **kwargs: Any) -> Any:
        return agent_worker(
            fake,
            database_url=self.database_url,
            redis_url=self.redis_url,
            attachment_root=self.root,
            **kwargs,
        )

    async def generate(self, *, proceed: bool = True) -> dict[str, Any]:
        """送出需求；`proceed`（預設）接著確認文件並 continue（#86），`task` 是跑完後的狀態。"""
        response = await self.member.post(
            GENERATE, {"project_id": self.project_id, "request": REQUEST}
        )
        assert response.status_code == 202, response.text
        data: dict[str, Any] = response.json()["data"]
        if proceed:
            assert data["task"]["status"] == "waiting_user"
            assert data["task"]["result"]["waiting_reason"] == "confirm_documents"
            await confirm_and_continue(self.owner, data["task_id"])
            data["task"] = await self.task(data["task_id"])
        return data

    async def task(self, task_id: str) -> dict[str, Any]:
        response = await self.member.get(f"{TASKS}/{task_id}")
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def contracts(self, conversation_id: str) -> list[dict[str, Any]]:
        response = await self.member.get(
            f"{PROJECTS}/{self.project_id}/specifications",
            conversation_id=conversation_id,
            type="service_contract",
            latest="false",
        )
        assert response.status_code == 200, response.text
        items: list[dict[str, Any]] = response.json()["data"]
        return sorted(items, key=lambda item: item["version"])

    async def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        response = await self.member.get(f"/api/v1/conversations/{conversation_id}/messages")
        data: list[dict[str, Any]] = response.json()["data"]
        return data

    async def events(self, task_id: str) -> list[SseEvent]:
        """任務樹的事件（直接讀 task_events；確認後父任務是 queued，任務 SSE 串流不會結束）。"""
        tree = select(AgentTask.id).where(
            (AgentTask.id == uuid.UUID(task_id)) | (AgentTask.parent_task_id == uuid.UUID(task_id))
        )
        rows = await _rows(
            self.database_url,
            select(TaskEvent.id, TaskEvent.event_type, TaskEvent.payload)
            .where(TaskEvent.task_id.in_(tree))
            .order_by(TaskEvent.id),
        )
        return [
            SseEvent(id=row.id, event=row.event_type, data={"payload": row.payload}) for row in rows
        ]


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
        po_member = await sign_in(c, await create_user_in(db, dept, PROJECT_OWNER))
        project = await make_project(owner, "工時管理專案")
        for actor in (member, po_member):
            added = await add_member(owner, str(project["id"]), actor.account)
            assert added.status_code == 201, added.text
        yield World(
            db,
            redis_url,
            tmp_path,
            apps[0],
            owner,
            member,
            outsider,
            auditor,
            admin,
            po_member,
            project,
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


async def _failed_events(database_url: str, task_id: str) -> list[Any]:
    rows = await _rows(
        database_url,
        select(EventOutbox.project_id, EventOutbox.actor_user_id, EventOutbox.payload).where(
            EventOutbox.event_type == "agent_task.failed"
        ),
    )
    return [row for row in rows if row.payload["task"]["id"] == task_id]


def _stages(task: dict[str, Any]) -> dict[str, str]:
    return {child["stage"]: child["status"] for child in task["children"]}


def _two_services() -> FakeStep:
    return contract_step(sample_api_service(), sample_page_service())


def _waiting_script(*more: FakeStep) -> FakeProvider:
    return FakeProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            automation_none_step(),
            _two_services(),
            *more,
        ]
    )


# ---- 需求含 DSL 做不到的項目 → waiting_user ----


async def test_contract_with_services_waits_then_owner_confirms(world: World) -> None:
    fake = _waiting_script()
    with world.worker(fake):
        data = await world.generate()
    task = data["task"]
    task_id, conversation_id = task["id"], data["conversation_id"]

    # 任務進 waiting_user：架構設計等 Owner 確認，程式碼階段 queued
    assert task["status"] == "waiting_user"
    stages = _stages(task)
    assert stages["requirement"] == "succeeded" and stages["architecture"] == "waiting_user"
    assert [stages[key] for key in CODE_STAGES] == ["queued"] * 5
    assert task["result"]["waiting_stage"] == "architecture"
    assert task["result"]["waiting_reason"] == "confirm_contract"
    assert task["result"]["contract_version"] == 1 and task["result"]["services"] == 2
    assert task["result"]["questions"] == []

    # SERVICE_CONTRACT v1（draft）：Markdown＋JSON，JSON 通過 schema 且能交給 codegen
    [v1] = await world.contracts(conversation_id)
    assert v1["version"] == 1 and v1["status"] == "draft"
    assert v1["filename"] == "SERVICE_CONTRACT.md" and v1["id"] == task["result"]["contract_id"]
    detail = (await world.member.get(f"{SPECS}/{v1['id']}")).json()["data"]
    assert detail["content"].startswith("# 服務合約 v1")
    contract = parse_service_contract(detail["structured"])
    assert [s.name for s in contract.services] == ["workhour_report", "workhour_page"]
    assert contract.services[0].endpoints[0].path == "/reports/weekly"
    assert contract.services[0].required_secrets == ["HR_API_KEY"]
    assert MANIFEST_FILENAME in render_repo(contract.codegen_services())

    # 對話有 A03 的摘要；對話狀態 waiting_user
    messages = await world.messages(conversation_id)
    assert (messages[-1]["role"], messages[-1]["agent_code"]) == ("agent", "A03")
    assert "服務合約 v1" in messages[-1]["content"]
    assert "`workhour_report`（api，新增）" in messages[-1]["content"]
    [conversation] = await _rows(
        world.database_url,
        select(Conversation.status).where(Conversation.id == uuid.UUID(conversation_id)),
    )
    assert conversation.status == "waiting_user"

    # 非 Owner 確認 403（含平台角色是 Project Owner、但在這個專案只是成員的人）；看不到 404
    for actor in (world.member, world.po_member, world.auditor):
        denied = await actor.post(f"{SPECS}/{v1['id']}/confirm", {})
        assert denied.status_code == 403, denied.text
        assert denied.json()["error"]["message"] == "只有專案 Owner 可以確認服務合約"
    assert (await world.outsider.post(f"{SPECS}/{v1['id']}/confirm", {})).status_code == 404
    assert (await world.task(task_id))["status"] == "waiting_user"

    # Owner 確認 → 任務離開 waiting_user；架構設計 succeeded，後續階段 queued（本票不執行）
    confirmed = await world.owner.post(f"{SPECS}/{v1['id']}/confirm", {})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["data"]["status"] == "confirmed"
    after = await world.task(task_id)
    assert after["status"] == "queued"
    stages = _stages(after)
    assert stages["architecture"] == "succeeded"
    assert [stages[key] for key in CODE_STAGES] == ["queued"] * 5
    assert after["result"]["contract_status"] == "confirmed"
    assert after["result"]["code_stages"] == "queued"
    assert "waiting_reason" not in after["result"] and "questions" not in after["result"]
    architecture = next(c for c in after["children"] if c["stage"] == "architecture")
    assert architecture["result"]["confirmed_by"] == str(world.owner.id)
    assert "checkpoint" not in architecture["result"]
    # 確認不呼叫模型，也不執行程式碼階段（8＝需求 2＋DSL 4＋自動化流程 1＋架構設計 1）
    assert fake.calls == 8

    messages = await world.messages(conversation_id)
    assert messages[-1]["role"] == "system" and "服務合約 v1 已確認" in messages[-1]["content"]
    [conversation] = await _rows(
        world.database_url,
        select(Conversation.status).where(Conversation.id == uuid.UUID(conversation_id)),
    )
    assert conversation.status == "open"

    # SSE：架構設計 waiting_user（帶 waiting_reason）→ stage.completed，父任務 → queued
    events = await world.events(task_id)
    child_waiting = [
        e.data["payload"]
        for e in events
        if e.event == "task.status"
        and e.data["payload"]["stage"] == "architecture"
        and e.data["payload"]["status"] == "waiting_user"
    ]
    assert child_waiting and child_waiting[0]["waiting_reason"] == "confirm_contract"
    assert child_waiting[0]["contract_id"] == v1["id"]
    assert any(
        e.event == "stage.completed" and e.data["payload"]["stage"] == "architecture"
        for e in events
    )
    parent = [
        e.data["payload"]["status"]
        for e in events
        if e.event == "task.status" and e.data["payload"]["parent_task_id"] is None
    ]
    assert parent[-2:] == ["waiting_user", "queued"]

    # 稽核
    [audit] = await _rows(
        world.database_url,
        select(AuditLog.user_id, AuditLog.details).where(
            AuditLog.action == "contract.confirm", AuditLog.resource_id == v1["id"]
        ),
    )
    assert audit.user_id == world.owner.id
    assert audit.details["task_id"] == task_id and audit.details["services"] == 2

    # 重複確認不變
    again = await world.owner.post(f"{SPECS}/{v1['id']}/confirm", {})
    assert again.status_code == 200
    assert (await world.task(task_id))["status"] == "queued"


# ---- 確認後交給 worker 執行程式碼階段（#53）----


async def test_confirmed_task_is_dispatched_and_keeps_conversation_busy(world: World) -> None:
    """#53 起合約確認後父任務會交給 worker 執行程式碼階段（流程見 test_code_agents.py），
    所以它算進行中：同一段對話送出新需求回 409（#52 時是停住、不算進行中）。"""
    fake = _waiting_script()
    with world.worker(fake):
        data = await world.generate()
        task_id, conversation_id = data["task_id"], data["conversation_id"]
        [v1] = await world.contracts(conversation_id)
        dispatched: list[uuid.UUID] = []
        world.app.state.enqueue_agent_task = dispatched.append
        assert (await world.owner.post(f"{SPECS}/{v1['id']}/confirm", {})).status_code == 200
        assert dispatched == [uuid.UUID(task_id)]
        queued = await world.task(task_id)
        assert queued["status"] == "queued"
        assert [_stages(queued)[key] for key in CODE_STAGES] == ["queued"] * 5

        busy = await world.member.post(
            GENERATE,
            {
                "project_id": world.project_id,
                "conversation_id": conversation_id,
                "request": "報表改成用 DSL 的 Dashboard 就好",
            },
        )
    assert busy.status_code == 409, busy.text
    assert fake.calls == 8


async def test_confirm_marks_task_failed_when_queue_unavailable(world: World) -> None:
    fake = _waiting_script()
    with world.worker(fake):
        data = await world.generate()
        [v1] = await world.contracts(data["conversation_id"])

        def broken(task_id: uuid.UUID) -> None:
            raise RuntimeError("broker down")

        world.app.state.enqueue_agent_task = broken
        confirmed = await world.owner.post(f"{SPECS}/{v1['id']}/confirm", {})
    assert confirmed.status_code == 200 and confirmed.json()["data"]["status"] == "confirmed"
    task = await world.task(data["task_id"])
    assert task["status"] == "failed" and task["error"]["code"] == "queue_unavailable"
    # 父任務轉 failed 也要寫 outbox 的 agent_task.failed（#69、#134）
    [event] = await _failed_events(world.database_url, data["task_id"])
    assert event.actor_user_id == world.member.id
    assert str(event.project_id) == world.project_id
    assert event.payload["task"]["status"] == "failed"
    assert event.payload["error"] == {
        "code": "queue_unavailable",
        "stage": None,
        "detail_code": "AI_QUEUE_UNAVAILABLE",
    }


# ---- 修改意見 → v2，v1 保留 ----


async def test_owner_feedback_creates_v2_and_keeps_v1(world: World) -> None:
    revised = contract_step(
        sample_api_service(
            endpoints=[
                {"method": "GET", "path": "/reports/weekly", "summary": "取得週工時統計"},
                {"method": "GET", "path": "/reports/weekly/{week}/pdf", "summary": "下載 PDF"},
            ]
        ),
        call_id="toolu_v2",
        change_summary="workhour_report 改成產出 PDF；移除自訂頁面",
    )
    fake = _waiting_script(revised)
    with world.worker(fake):
        data = await world.generate()
        task_id, conversation_id = data["task_id"], data["conversation_id"]
        [v1] = await world.contracts(conversation_id)

        # Owner 在對話回覆修改意見 → 同一張圖重跑、產生新版
        reply = await world.owner.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            {"content": "不要自訂頁面，報表改成 PDF", "reply_to_task_id": task_id},
        )
        assert reply.status_code == 201, reply.text
        assert reply.json()["data"]["task_id"] == task_id

    task = await world.task(task_id)
    assert task["status"] == "waiting_user"
    assert task["result"]["contract_version"] == 2 and task["result"]["services"] == 1
    assert _stages(task)["architecture"] == "waiting_user"

    contracts = await world.contracts(conversation_id)
    assert [(c["version"], c["status"]) for c in contracts] == [(1, "draft"), (2, "draft")]
    v2 = contracts[1]
    assert v2["supersedes_id"] == v1["id"]
    v2_detail = (await world.member.get(f"{SPECS}/{v2['id']}")).json()["data"]
    assert v2_detail["structured"]["mode"] == "revision"
    assert v2_detail["structured"]["change_summary"].startswith("workhour_report 改成產出 PDF")
    v1_detail = (await world.member.get(f"{SPECS}/{v1['id']}")).json()["data"]
    assert len(v1_detail["structured"]["services"]) == 2  # v1 原樣保留

    # 第二次執行的輸入含上一版合約與修改意見；需求文件不重產
    prompt = fake.requests[8].messages[0].content
    assert isinstance(prompt, str)
    assert "本對話上一版服務合約" in prompt and "不要自訂頁面，報表改成 PDF" in prompt
    assert fake.calls == 9
    messages = await world.messages(conversation_id)
    assert "服務合約 v2（上一版 v1" in messages[-1]["content"]

    # 等的是 v2：確認 v1 回 409；IT Admin（contracts.confirm）可以確認 v2
    stale = await world.owner.post(f"{SPECS}/{v1['id']}/confirm", {})
    assert stale.status_code == 409 and "v2" in stale.json()["error"]["message"]
    confirmed = await world.admin.post(f"{SPECS}/{v2['id']}/confirm", {})
    assert confirmed.status_code == 200, confirmed.text
    after = await world.task(task_id)
    assert after["status"] == "queued" and after["result"]["contract_version"] == 2


# ---- 全部由 DSL 涵蓋 → skipped ----


async def test_contract_without_services_skips_code_stages(world: World) -> None:
    fake = FakeProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            automation_none_step(),
            contract_step(),
        ]
    )
    with world.worker(fake):
        data = await world.generate()
    task = data["task"]
    assert task["status"] == "succeeded"
    stages = _stages(task)
    assert stages["requirement"] == stages["architecture"] == "succeeded"
    assert [stages[key] for key in CODE_STAGES] == ["skipped"] * 5
    [v1] = await world.contracts(data["conversation_id"])
    assert v1["status"] == "draft"  # 沒有服務不需要確認
    events = await world.events(task["id"])
    skipped = {
        e.data["payload"]["stage"]
        for e in events
        if e.event == "task.status" and e.data["payload"]["status"] == "skipped"
    }
    # 自動化流程（P6-g2 #72）判斷不需要時也是 skipped
    assert skipped == {*CODE_STAGES, "automation"}


# ---- Token 預算與取消 ----


async def test_token_budget_exhausted_in_architecture_fails(world: World) -> None:
    default = AGENTS_BY_CODE["A03"].token_budget
    await _execute(
        world.database_url, update(Agent).where(Agent.code == "A03").values(token_budget=1000)
    )
    try:
        fake = FakeProvider(
            [
                submit_step(),
                summary_step(),
                # 四個 DSL 階段（A03 也在其中）用量要小於 A03 的預算 1000，才會是架構設計用完
                *generation_steps(input_tokens=100, output_tokens=50),
                automation_none_step(),
                _two_services(),
            ]
        )
        with world.worker(fake):
            data = await world.generate()
    finally:
        await _execute(
            world.database_url,
            update(Agent).where(Agent.code == "A03").values(token_budget=default),
        )
    task = data["task"]
    assert task["status"] == "failed"
    assert task["error"]["code"] == "budget_exceeded" and task["error"]["stage"] == "architecture"
    assert _stages(task)["architecture"] == "failed"
    assert await world.contracts(data["conversation_id"]) == []
    assert fake.calls == 8  # 用完預算後不再呼叫（含自動化流程 A08 的一次，P6-g2 #72）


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


async def test_cancel_during_architecture_stops_provider_calls(world: World) -> None:
    # 架構設計第一次呼叫故意不交合約（延遲 1.5 秒）；趁它還在跑時取消，第二次呼叫就不應該發生
    fake = FakeProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            automation_none_step(),
            FakeStep.reply("我先想想架構", delay_seconds=1.5),
            _two_services(),
        ]
    )
    background = BackgroundWorker()
    world.app.state.enqueue_agent_task = background
    with world.worker(fake):
        data = await world.generate(proceed=False)
        await _until(lambda: fake.calls == 2)  # 需求分析完成、停在確認文件閘門
        await background.join()
        await confirm_and_continue(world.owner, data["task_id"])
        await _until(lambda: fake.calls == 8)  # 含自動化流程（A08）的一次
        response = await world.member.post(f"{TASKS}/{data['task_id']}/cancel", {})
        assert response.status_code == 202, response.text
        await background.join()
    task = await world.task(data["task_id"])
    assert task["status"] == "cancelled"
    stages = _stages(task)
    assert stages["requirement"] == "succeeded"
    assert stages["architecture"] == "cancelled"
    assert [stages[key] for key in CODE_STAGES] == ["cancelled"] * 5
    assert fake.calls == 8
    assert await world.contracts(data["conversation_id"]) == []


async def test_cancel_while_waiting_for_contract(world: World) -> None:
    fake = _waiting_script(contract_step(call_id="toolu_never"))
    with world.worker(fake):
        data = await world.generate()
        task_id, conversation_id = data["task_id"], data["conversation_id"]
        cancelled = await world.member.post(f"{TASKS}/{task_id}/cancel", {})
        assert cancelled.status_code == 202, cancelled.text
        # 取消後回覆不會再讓 Agent 執行
        said = await world.owner.post(
            f"/api/v1/conversations/{conversation_id}/messages", {"content": "再改一下"}
        )
        assert said.status_code == 201 and said.json()["data"]["task_id"] is None
    assert fake.calls == 8
    task = await world.task(task_id)
    assert task["status"] == "cancelled"
    assert {status for key, status in _stages(task).items() if key in CODE_STAGES} == {"cancelled"}
    # 任務結束後仍可確認文件本身，任務狀態不變
    [v1] = await world.contracts(conversation_id)
    confirmed = await world.owner.post(f"{SPECS}/{v1['id']}/confirm", {})
    assert confirmed.status_code == 200
    assert (await world.task(task_id))["status"] == "cancelled"
    [row] = await _rows(
        world.database_url,
        select(Specification.status).where(Specification.id == uuid.UUID(v1["id"])),
    )
    assert row.status == "confirmed"
    assert (
        await _rows(
            world.database_url,
            select(AgentTask.status).where(AgentTask.id == uuid.UUID(task_id)),
        )
    )[0].status == "cancelled"
