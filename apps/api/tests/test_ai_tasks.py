"""一句話需求 → Orchestrator → Requirement Agent → 五份文件（#27）。

連真的 PostgreSQL／Redis；模型一律用 FakeProvider；Celery 用 eager 模式（同一個請求內跑完）。

身分：owner／member（專案成員，General User）、outsider（同部門非成員）、auditor、
nobody（沒有任何角色 → 沒有 conversations.read）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER
from app.models import AgentExecution, AgentTask, Attachment, Conversation, LlmCall, Specification
from jb_one_llm.testing import FakeProvider, FakeStep
from tests.attachment_samples import png_bytes
from tests.conftest import ClientFactory, create_user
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
    CONTRACT_INPUT_TOKENS,
    CONTRACT_OUTPUT_TOKENS,
    GENERATE,
    GENERATION_INPUT_TOKENS,
    GENERATION_OUTPUT_TOKENS,
    SUBMIT_INPUT_TOKENS,
    SUBMIT_OUTPUT_TOKENS,
    SUMMARY_INPUT_TOKENS,
    SUMMARY_OUTPUT_TOKENS,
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

EXPECTED_SEQUENCE = [
    ("task.status", "queued"),
    ("task.status", "running"),
    ("stage.started", "requirement"),
    ("usage.updated", "generate"),
    *[
        ("document.created", t)
        for t in ("prd", "srs", "user_stories", "acceptance_criteria", "business_rules")
    ],
    ("usage.updated", "summary"),
    ("stage.completed", "requirement"),
    # 確認文件閘門（#86）：父任務 waiting_user；Owner 確認文件並 continue 後 queued → running
    ("task.status", "waiting_user"),
    ("task.status", "queued"),
    ("task.status", "running"),
    # 四個 DSL 階段各呼叫一次模型；app_release 是平台邏輯（不呼叫模型）
    ("stage.started", "app_skeleton"),
    ("usage.updated", "generate"),
    ("stage.completed", "app_skeleton"),
    ("stage.started", "data_model"),
    ("usage.updated", "generate"),
    ("stage.completed", "data_model"),
    ("stage.started", "ui"),
    ("usage.updated", "generate"),
    ("stage.completed", "ui"),
    ("stage.started", "workflow"),
    ("usage.updated", "generate"),
    ("stage.completed", "workflow"),
    ("stage.started", "app_release"),
    ("stage.completed", "app_release"),
    # 自動化流程（A08，P6-g2 #72）：需求沒有通知、排程或串接 → 不呼叫模型、skipped
    # （子任務的 task.status 不列）
    ("stage.started", "automation"),
    # 架構設計（A03，#52）：合約沒有服務 → 程式碼階段 skipped（子任務的 task.status 不列）
    ("stage.started", "architecture"),
    ("usage.updated", "generate"),
    ("document.created", "service_contract"),
    ("stage.completed", "architecture"),
    # 測試（A09，P5-b1 #75，平台邏輯）：對測試版本跑 QA（qa.* 事件不列）
    ("stage.started", "testing"),
    ("stage.completed", "testing"),
    ("task.status", "succeeded"),
]


def _full_script() -> list[FakeStep]:
    """需求分析 → 四個 DSL 階段 → 架構設計（沒有服務）。"""
    return [submit_step(), summary_step(), *generation_steps(), contract_step()]


def _key(event: SseEvent) -> tuple[str, str] | None:
    payload = event.data["payload"]
    if event.event == "task.status":
        return (event.event, payload["status"]) if payload["parent_task_id"] is None else None
    if event.event.startswith("stage."):
        return (event.event, payload["stage"])
    if event.event == "usage.updated":
        return (event.event, payload["step"])
    if event.event == "document.created":
        return (event.event, payload["specification"]["document_type"])
    return None


def _sequence(events: list[SseEvent]) -> list[tuple[str, str]]:
    return [key for event in events if (key := _key(event)) is not None]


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
    nobody: Actor
    project: dict[str, Any]
    other_project: dict[str, Any]

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    async def generate(self, actor: Actor | None = None, **body: Any) -> Any:
        payload = {"project_id": self.project_id, "request": "幫我建一套設備管理系統", **body}
        return await (actor or self.member).post(GENERATE, payload)

    async def ticket(self, actor: Actor | None = None, project_id: str | None = None) -> str:
        response = await (actor or self.member).post(
            TICKET, {"project_id": project_id or self.project_id}
        )
        assert response.status_code == 200, response.text
        ticket: str = response.json()["data"]["ticket"]
        return ticket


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
        nobody = await sign_in(c, await create_user(db, roles=()))
        project = await make_project(owner, "設備管理專案")
        assert (await add_member(owner, str(project["id"]), member.account)).status_code == 201
        other = await make_project(outsider, "別人的專案")
        yield World(
            db,
            redis_url,
            tmp_path,
            apps[0],
            owner,
            member,
            outsider,
            auditor,
            nobody,
            project,
            other,
        )


def _worker(world: World, fake: FakeProvider, **settings: Any) -> Any:
    return agent_worker(
        fake,
        database_url=world.database_url,
        redis_url=world.redis_url,
        attachment_root=world.root,
        **settings,
    )


async def _generate_through(world: World, **body: Any) -> str:
    """送出需求、確認六份文件並 continue（#86）；回傳任務 id（需在 `_worker` 區塊內呼叫）。"""
    response = await world.generate(**body)
    assert response.status_code == 202, response.text
    task_id: str = response.json()["data"]["task_id"]
    await confirm_and_continue(world.owner, task_id)
    return task_id


async def _rows(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(stmt)).all())
    finally:
        await engine.dispose()


async def _task_events(world: World, task_id: str, **query: str) -> tuple[int, list[SseEvent]]:
    ticket = await world.ticket()
    response = await world.member.client.get(
        f"{TASKS}/{task_id}/events", params={"ticket": ticket, **query}
    )
    return response.status_code, parse_sse(response.text)


# ---- 一次到底 ----


async def test_generate_runs_requirement_agent_to_completion(world: World) -> None:
    fake = FakeProvider([submit_step(), summary_step(), *generation_steps(), contract_step()])
    with _worker(world, fake):
        response = await world.generate()
        assert response.status_code == 202, response.text
        data = response.json()["data"]
        # 需求分析完成後停在確認文件閘門（#86）；確認六份文件、continue 之後才往下跑
        assert data["task"]["status"] == "waiting_user"
        assert data["task"]["result"]["waiting_reason"] == "confirm_documents"
        assert fake.calls == 2
        await confirm_and_continue(world.owner, data["task_id"])
        task = (await world.member.get(f"{TASKS}/{data['task_id']}")).json()["data"]
    assert task["status"] == "succeeded"
    assert task["agent_code"] == "A01" and task["task_type"] == "generate"
    # 需求分析 6 步（#64 含知識庫檢索）＋四個 DSL 階段各 3 步＋發布 4 步
    # ＋自動化流程 4 步（P6-g2 #72）＋架構設計 3 步（#52、#86）＋測試 3 步（P5-b1 #75）
    assert data["estimated_steps"] == 6 + 4 * 3 + 4 + 4 + 3 + 3
    assert data["message"]["role"] == "user" and data["message"]["task_id"] == task["id"]
    children = task["children"]
    assert [c["stage"] for c in children] == [
        "requirement",
        "app_skeleton",
        "data_model",
        "ui",
        "workflow",
        "app_release",
        "automation",
        "architecture",
        "database",
        "backend",
        "frontend",
        "build",
        "deployment",
        "testing",
    ]
    assert children[0]["stage"] == "requirement" and children[0]["status"] == "succeeded"
    assert {c["status"] for c in children[1:6]} == {"succeeded"}
    # 需求沒有通知、排程或串接：自動化流程（P6-g2 #72）不呼叫模型、skipped
    assert children[6]["stage"] == "automation" and children[6]["status"] == "skipped"
    # 合約沒有服務（全部由 DSL 涵蓋）：架構設計完成、程式碼階段 skipped、父任務 succeeded（#52）
    assert children[7]["status"] == "succeeded" and children[7]["agent_code"] == "A03"
    assert {c["status"] for c in children[8:13]} == {"skipped"}
    # 測試（P5-b1 #75）：接在架構設計之後對測試版本跑 QA
    assert children[13]["stage"] == "testing" and children[13]["status"] == "succeeded"
    assert task["result"]["code_stages"] == "skipped"
    generation_in, generation_out = GENERATION_INPUT_TOKENS * 4, GENERATION_OUTPUT_TOKENS * 4
    assert task["usage"] == {
        "input_tokens": (
            SUBMIT_INPUT_TOKENS + SUMMARY_INPUT_TOKENS + generation_in + CONTRACT_INPUT_TOKENS
        ),
        "output_tokens": (
            SUBMIT_OUTPUT_TOKENS + SUMMARY_OUTPUT_TOKENS + generation_out + CONTRACT_OUTPUT_TOKENS
        ),
        # A02 用 sonnet（每百萬 Token 輸入 2、輸出 10 美元），A03 預設 opus（4、20）；
        # 四個 DSL 階段：A03 應用架構（opus）、A05／A04／A08（sonnet）
        "cost_twd": pytest.approx(
            (
                (1500 * 2 + 3520 * 10)
                + (4000 * 4 + 2500 * 20)
                + 3 * (4000 * 2 + 2500 * 10)
                + (2000 * 4 + 800 * 20)
            )
            / 1_000_000
            * 32,
            abs=0.0001,
        ),
    }
    assert task["result"]["version"] == 1 and len(task["result"]["documents"]) == 6
    assert task["last_event_id"] is not None

    task_id = uuid.UUID(task["id"])
    child_id = uuid.UUID(children[0]["id"])
    architecture_id = uuid.UUID(children[7]["id"])
    conversation_id = uuid.UUID(data["conversation_id"])

    # 五份文件＋JSON 存為 v1（draft；continue 前已全部確認，#86）
    specs = await _rows(
        world.database_url,
        select(
            Specification.document_type,
            Specification.version,
            Specification.status,
            Specification.source_task_id,
        ).where(Specification.conversation_id == conversation_id),
    )
    requirement_specs = [s for s in specs if s.document_type != "service_contract"]
    assert sorted(s.document_type for s in requirement_specs) == sorted(
        ["prd", "srs", "user_stories", "acceptance_criteria", "business_rules", "structured"]
    )
    assert {(s.version, s.status, s.source_task_id) for s in requirement_specs} == {
        (1, "confirmed", child_id)
    }
    # 架構設計的服務合約 v1（draft）
    [contract] = [s for s in specs if s.document_type == "service_contract"]
    assert (contract.version, contract.status, contract.source_task_id) == (
        1,
        "draft",
        architecture_id,
    )

    # 對話多一則 Agent 訊息，狀態 completed
    messages = (await world.member.get(f"/api/v1/conversations/{conversation_id}/messages")).json()
    roles = [(m["role"], m["agent_code"]) for m in messages["data"]]
    assert roles == [
        ("user", None),
        ("agent", "A02"),
        ("system", None),  # 確認文件閘門（#86）
        ("system", None),  # 開始生成應用（continue）
        ("agent", "A11"),
        ("agent", "A03"),
        ("agent", "A09"),  # QA 通過（P5-b1 #75）
    ]
    agent_message = messages["data"][1]
    assert agent_message["task_id"] == str(task_id)
    assert "功能模組：2 個" in agent_message["content"]
    [conversation] = await _rows(
        world.database_url, select(Conversation.status).where(Conversation.id == conversation_id)
    )
    assert conversation.status == "completed"

    # agent_executions：Token、成本、engine 版本
    [execution] = await _rows(
        world.database_url, select(AgentExecution).where(AgentExecution.task_id == child_id)
    )
    assert (execution.token_input, execution.token_output) == (1500, 3520)
    assert execution.cost_twd > 0 and execution.engine_version
    assert execution.status == "succeeded" and execution.agent_code == "A02"
    assert execution.model_name == "claude-sonnet-5-5"

    # Gateway 呼叫帶齊 metadata
    request = fake.requests[0]
    assert request.metadata.task_id == child_id
    assert request.metadata.agent_code == "A02"
    assert str(request.metadata.project_id) == world.project_id
    assert request.metadata.user_id == world.member.id
    assert request.metadata.task_budget_remaining_tokens == 300_000
    assert request.model == "claude-sonnet-5-5"
    calls = await _rows(world.database_url, select(LlmCall).where(LlmCall.task_id == child_id))
    assert len(calls) == 2  # 產生文件＋更新專案摘要
    assert all(c.agent_code == "A02" and c.user_id == world.member.id for c in calls)

    # 任務查詢與執行日誌
    detail = (await world.member.get(f"{TASKS}/{task_id}")).json()["data"]
    assert detail["status"] == "succeeded" and len(detail["children"]) == 14
    logs = (await world.member.get(f"{TASKS}/{task_id}/logs")).json()["data"]
    assert [entry["stage"] for entry in logs] == [
        "requirement",
        "app_skeleton",
        "data_model",
        "ui",
        "workflow",
        "app_release",
        "automation",
        "architecture",
        "testing",
    ]
    types = [entry["type"] for entry in logs[0]["log"]]
    assert types[0] == "status" and types[-1] == "status" and "llm_call" in types
    llm = next(e for e in logs[0]["log"] if e["type"] == "llm_call")
    assert llm["step"] == "generate" and llm["tool_calls"] == ["submit_requirements"]

    # 規格文件 API
    listing = (
        await world.member.get(
            f"{PROJECTS}/{world.project_id}/specifications", conversation_id=str(conversation_id)
        )
    ).json()["data"]
    assert len(listing) == 7 and {item["version"] for item in listing} == {1}
    prd = next(item for item in listing if item["document_type"] == "prd")
    assert prd["filename"] == "PRD.md"
    content = (await world.member.get(f"/api/v1/specifications/{prd['id']}")).json()["data"]
    assert content["content"].startswith("# 設備管理系統 PRD")
    structured = next(item for item in listing if item["document_type"] == "structured")
    detail_json = (await world.member.get(f"/api/v1/specifications/{structured['id']}")).json()
    assert detail_json["data"]["content"] is None
    assert len(detail_json["data"]["structured"]["modules"]) == 2


async def test_second_generate_in_same_conversation_creates_version_two(world: World) -> None:
    fake = FakeProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
            submit_step("toolu_2"),
            summary_step(),
            *generation_steps(),
            # 同對話已有合約 v1：這次是修改版，change_summary 必填
            contract_step(change_summary="加上盤點，仍全部由 DSL 涵蓋"),
        ]
    )
    with _worker(world, fake):
        first = (await world.generate()).json()["data"]
        await confirm_and_continue(world.owner, first["task_id"])
        second = await world.generate(conversation_id=first["conversation_id"], request="再加盤點")
        assert second.status_code == 202, second.text
        second_id = second.json()["data"]["task_id"]
        await confirm_and_continue(world.owner, second_id)
        second_task = (await world.member.get(f"{TASKS}/{second_id}")).json()["data"]
    assert second_task["result"]["version"] == 2
    path = f"{PROJECTS}/{world.project_id}/specifications"
    latest = (await world.member.get(path, conversation_id=first["conversation_id"])).json()
    assert {item["version"] for item in latest["data"]} == {2}
    everything = await world.member.get(
        path, conversation_id=first["conversation_id"], latest="false"
    )
    assert len(everything.json()["data"]) == 12 + 2  # 兩版需求文件＋兩版服務合約


# ---- SSE ----


async def test_task_events_sequence_and_last_event_id_replay(world: World) -> None:
    with _worker(world, FakeProvider(_full_script())):
        task_id = await _generate_through(world)

    status, events = await _task_events(world, task_id)
    assert status == 200
    assert _sequence(events) == EXPECTED_SEQUENCE
    ids = [e.id or 0 for e in events]
    assert all(ids) and ids == sorted(ids)
    assert [e.event for e in events].count(
        "message.created"
    ) == 7  # 需求、A02、閘門與 continue 的系統訊息、A11、A03、A09（QA，P5-b1 #75）

    # 帶 Last-Event-ID 重連：只補發之後的事件
    cut = events[3].id
    assert cut is not None
    ticket = await world.ticket()
    response = await world.member.client.get(
        f"{TASKS}/{task_id}/events",
        params={"ticket": ticket},
        headers={"Last-Event-ID": str(cut)},
    )
    replayed = parse_sse(response.text)
    assert [e.id for e in replayed] == [e.id for e in events if e.id is not None and e.id > cut]
    # query 參數（EventSource 重建連線時用）也可以
    status, by_query = await _task_events(world, task_id, last_event_id=str(cut))
    assert [e.id for e in by_query] == [e.id for e in replayed]


async def test_project_events_stream_live_then_replay(world: World) -> None:
    ticket = await world.ticket()
    stream = await open_sse(
        world.app, f"/api/v1/projects/{world.project_id}/events?ticket={ticket}"
    )
    try:
        assert stream.status == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        with _worker(world, FakeProvider(_full_script())):
            task_id = await _generate_through(world)
        events = await stream.wait_for(
            lambda evs: any(_key(e) == ("task.status", "succeeded") for e in evs)
        )
    finally:
        await stream.close()
    mine = [
        e
        for e in events
        if e.data.get("payload")
        and e.data["task_id"]
        in {
            task_id,
            *(
                c["id"]
                for c in (await world.member.get(f"{TASKS}/{task_id}")).json()["data"]["children"]
            ),
        }
    ]
    assert _sequence(mine) == EXPECTED_SEQUENCE
    created = [e for e in mine if e.event == "message.created"]
    assert [e.data["payload"]["message"]["role"] for e in created] == [
        "user",
        "agent",
        "system",
        "system",
        "agent",
        "agent",
        "agent",
    ]

    # 斷線後帶 Last-Event-ID 重連：補發資料庫裡較新的事件
    cut = mine[2].id
    ticket = await world.ticket()
    again = await open_sse(
        world.app,
        f"/api/v1/projects/{world.project_id}/events?ticket={ticket}",
        headers={"Last-Event-ID": str(cut)},
    )
    try:
        replayed = await again.wait_for(
            lambda evs: any(_key(e) == ("task.status", "succeeded") for e in evs)
        )
    finally:
        await again.close()
    # 補發的是專案的全部事件：含不屬於任務樹的 `deploy.completed`（Metadata 階段部署測試環境，
    # #54 的部署流程以應用為單位推播，沒有 task_id）
    assert [e.id for e in replayed] == [e.id for e in events if e.id and cut and e.id > cut]
    extra = [e for e in replayed if e.id not in {m.id for m in mine}]
    assert [e.event for e in extra] == ["deploy.completed"]


async def test_heartbeat_when_idle(world: World) -> None:
    world.app.state.settings = world.app.state.settings.model_copy(
        update={"sse_heartbeat_seconds": 0.2}
    )
    ticket = await world.ticket()
    stream = await open_sse(
        world.app, f"/api/v1/projects/{world.project_id}/events?ticket={ticket}"
    )
    try:
        events = await stream.wait_for(lambda evs: any(e.event == "heartbeat" for e in evs), 5)
    finally:
        await stream.close()
    heartbeat = next(e for e in events if e.event == "heartbeat")
    assert heartbeat.id is None


async def test_ticket_is_single_use_and_expires(world: World) -> None:
    project_events = f"/api/v1/projects/{world.project_id}/events"
    ticket = await world.ticket()
    redis = Redis.from_url(world.redis_url, decode_responses=True)
    try:
        key = f"{world.app.state.settings.sse_redis_key_prefix}:ticket:{ticket}"
        assert 55 <= await redis.ttl(key) <= 60
        first = await open_sse(world.app, f"{project_events}?ticket={ticket}")
        await first.close()
        assert first.status == 200
        reused = await world.member.client.get(project_events, params={"ticket": ticket})
        assert reused.status_code == 401

        expiring = await world.ticket()
        await redis.pexpire(f"{world.app.state.settings.sse_redis_key_prefix}:ticket:{expiring}", 1)
        await asyncio.sleep(0.05)
    finally:
        await redis.aclose()
    expired = await world.member.client.get(project_events, params={"ticket": expiring})
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "UNAUTHORIZED"
    bogus = await world.member.client.get(project_events, params={"ticket": "not-a-ticket"})
    assert bogus.status_code == 401


async def test_ticket_and_subscription_permissions(world: World) -> None:
    # 沒有 conversations.read：拿不到 ticket
    assert (await world.nobody.post(TICKET, {"project_id": world.project_id})).status_code == 403
    # 非成員：拿不到這個專案的 ticket，也不能用自己專案的 ticket 訂閱別人的專案
    assert (await world.outsider.post(TICKET, {"project_id": world.project_id})).status_code == 404
    own = await world.ticket(world.outsider, str(world.other_project["id"]))
    response = await world.outsider.client.get(
        f"/api/v1/projects/{world.project_id}/events", params={"ticket": own}
    )
    assert response.status_code == 404
    # 不存在的任務
    ticket = await world.ticket()
    missing = await world.member.client.get(
        f"{TASKS}/{uuid.uuid4()}/events", params={"ticket": ticket}
    )
    assert missing.status_code == 404
    # 沒帶 ticket
    no_ticket = await world.member.client.get(f"/api/v1/projects/{world.project_id}/events")
    assert no_ticket.status_code == 422


async def test_task_access_and_generate_permissions(world: World) -> None:
    with _worker(world, FakeProvider([submit_step(), summary_step(), contract_step()])):
        task_id = (await world.generate()).json()["data"]["task_id"]
        assert (await world.generate(world.auditor)).status_code == 403
        assert (await world.generate(world.outsider)).status_code == 404
        assert (await world.generate(world.nobody)).status_code == 403
    assert (await world.outsider.get(f"{TASKS}/{task_id}")).status_code == 404
    assert (await world.outsider.get(f"{TASKS}/{task_id}/logs")).status_code == 404
    assert (await world.auditor.get(f"{TASKS}/{task_id}")).status_code == 200
    assert (await world.owner.get(f"{TASKS}/{task_id}")).status_code == 200
    assert (await world.member.get(f"{TASKS}/{uuid.uuid4()}")).status_code == 404
    specs = f"{PROJECTS}/{world.project_id}/specifications"
    assert (await world.outsider.get(specs)).status_code == 404
    listing = (await world.member.get(specs)).json()["data"]
    assert (
        await world.outsider.get(f"/api/v1/specifications/{listing[0]['id']}")
    ).status_code == 404


async def test_busy_conversation_and_queue_failure(world: World) -> None:
    world.app.state.enqueue_agent_task = lambda task_id: None  # 不執行，任務停在 queued
    first = await world.generate()
    assert first.status_code == 202
    assert first.json()["data"]["task"]["status"] == "queued"
    conversation_id = first.json()["data"]["conversation_id"]
    busy = await world.generate(conversation_id=conversation_id)
    assert busy.status_code == 409

    def broken(task_id: uuid.UUID) -> None:
        raise ConnectionError("broker down")

    world.app.state.enqueue_agent_task = broken
    failed = await world.generate()
    assert failed.status_code == 503
    [row] = await _rows(
        world.database_url,
        select(AgentTask.status, AgentTask.error)
        .where(AgentTask.parent_task_id.is_(None), AgentTask.created_by == world.member.id)
        .order_by(AgentTask.created_at.desc())
        .limit(1),
    )
    assert row.status == "failed" and row.error["code"] == "queue_unavailable"
    assert row.error["detail_code"] == "AI_QUEUE_UNAVAILABLE" and row.error["suggestion"]


# ---- 失敗 ----


async def test_provider_error_marks_task_failed_with_reason(world: World) -> None:
    fake = FakeProvider(default=FakeStep.error(503))
    with _worker(world, fake, ai_max_retries=0):
        response = await world.generate()
    assert response.status_code == 202, response.text
    task = response.json()["data"]["task"]
    assert task["status"] == "failed"
    assert task["result"]["error"]["code"] == "provider_unavailable"
    assert task["result"]["error"]["detail_code"] == "AI_PROVIDER_UNAVAILABLE"
    assert "重新執行" in task["result"]["error"]["suggestion"]
    message = task["result"]["error"]["message"]
    assert message.startswith("需求分析失敗：") and "模型供應商暫時無法使用" in message
    assert task["error"]["stage"] == "requirement"
    assert task["children"][0]["status"] == "failed"

    status, events = await _task_events(world, task["id"])
    assert status == 200
    sequence = _sequence(events)
    assert ("stage.failed", "requirement") in sequence
    assert sequence[-1] == ("task.status", "failed")
    failed = next(e for e in events if e.event == "stage.failed")
    assert failed.data["payload"]["error"]["message"] == message

    [execution] = await _rows(
        world.database_url,
        select(AgentExecution.status, AgentExecution.log).where(
            AgentExecution.task_id == uuid.UUID(task["children"][0]["id"])
        ),
    )
    assert execution.status == "failed"
    assert any(e["type"] == "llm_error" for e in execution.log)
    [conversation] = await _rows(
        world.database_url,
        select(Conversation.status).where(
            Conversation.id == uuid.UUID(response.json()["data"]["conversation_id"])
        ),
    )
    assert conversation.status == "open"


# ---- 圖片附件 ----


async def test_image_attachment_recognized_and_masked(world: World) -> None:
    conversation = (
        await world.member.post(
            f"{PROJECTS}/{world.project_id}/conversations", {"title": "設備借用單"}
        )
    ).json()["data"]
    upload = await world.member.client.post(
        f"{PROJECTS}/{world.project_id}/attachments",
        headers=world.member.headers,
        files={"file": ("借用單.png", png_bytes((32, 32)), "image/png")},
        data={"conversation_id": conversation["id"]},
    )
    assert upload.status_code == 201, upload.text
    attachment_id = upload.json()["data"]["id"]
    fake = FakeProvider(
        [
            FakeStep.reply(
                "借用人：王小明 手機 0912345678\n欄位：設備編號、借用日期", input_tokens=900
            ),
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
        ]
    )
    with _worker(world, fake):
        response = await world.generate(
            conversation_id=conversation["id"],
            request="依照附件的借用單建立系統",
            attachment_ids=[attachment_id],
        )
        assert response.status_code == 202, response.text
        await confirm_and_continue(world.owner, response.json()["data"]["task_id"])
        task = (await world.member.get(f"{TASKS}/{response.json()['data']['task_id']}")).json()[
            "data"
        ]
    assert task["status"] == "succeeded"
    assert task["usage"]["input_tokens"] == (
        900
        + SUBMIT_INPUT_TOKENS
        + SUMMARY_INPUT_TOKENS
        + GENERATION_INPUT_TOKENS * 4
        + CONTRACT_INPUT_TOKENS
    )

    [row] = await _rows(
        world.database_url,
        select(Attachment.extracted_text, Attachment.message_id).where(
            Attachment.id == uuid.UUID(attachment_id)
        ),
    )
    assert row.message_id is not None
    assert "0912345678" not in row.extracted_text
    assert "欄位：設備編號、借用日期" in row.extracted_text
    vision = fake.requests[0].messages[0].content
    assert isinstance(vision, list) and vision[0].type == "image"
    calls = await _rows(
        world.database_url,
        select(LlmCall.agent_code).where(LlmCall.task_id == uuid.UUID(task["children"][0]["id"])),
    )
    assert len(calls) == 3  # 辨識圖片、產生文件、更新專案摘要
