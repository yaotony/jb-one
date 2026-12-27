"""釐清問答（waiting_user）、修改指令產新版、文件確認、專案上下文（#28）。

連真的 PostgreSQL／Redis；模型一律用 FakeProvider；Celery 用 eager 模式（同一個請求內跑完）。
身分：owner（專案 Owner，General User）、member（專案成員）、outsider（非成員）、auditor、
it_admin（具 projects.manage 的管理者）。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from app.models import AgentExecution, AuditLog, Conversation, ProjectContext, Specification
from jb_one_agents.agents.requirement import ASK_TOOL_NAME
from jb_one_llm import GatewayRequest
from jb_one_llm.testing import FakeProvider, FakeStep
from jb_one_worker.runner import run_task
from tests.attachment_samples import png_bytes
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
    TICKET,
    SseEvent,
    agent_worker,
    ask_step,
    capture_app,
    confirm_and_continue,
    contract_step,
    generation_steps,
    open_sse,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

QUESTIONS = [
    "要管理哪些設備類別？",
    "誰可以核准借用？",
    "借用期限上限是幾天？",
    "逾期要通知誰？",
    "需要和資產系統串接嗎？",
]
SPECS = "/api/v1/specifications"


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

    def worker(self, fake: FakeProvider, **kwargs: Any) -> Any:
        return agent_worker(
            fake,
            database_url=self.database_url,
            redis_url=self.redis_url,
            attachment_root=self.root,
            **kwargs,
        )

    async def generate(self, actor: Actor | None = None, **body: Any) -> Any:
        payload = {"project_id": self.project_id, "request": "幫我建一套設備管理系統", **body}
        return await (actor or self.member).post(GENERATE, payload)

    async def say(self, conversation_id: str, content: str, **body: Any) -> Any:
        return await self.member.post(
            f"/api/v1/conversations/{conversation_id}/messages", {"content": content, **body}
        )

    async def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        response = await self.member.get(f"/api/v1/conversations/{conversation_id}/messages")
        data: list[dict[str, Any]] = response.json()["data"]
        return data

    async def specs(self, **params: Any) -> list[dict[str, Any]]:
        response = await self.member.get(f"{PROJECTS}/{self.project_id}/specifications", **params)
        assert response.status_code == 200, response.text
        data: list[dict[str, Any]] = response.json()["data"]
        return data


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


class _GatedProvider(FakeProvider):
    """第一次模型呼叫停在回覆前，直到 `release` 被設定。

    讓測試確定性地在「任務輸入已組好、模型還沒回覆」時插入動作，不靠 sleep 猜時間。
    """

    def __init__(self, script: list[FakeStep]) -> None:
        super().__init__(script)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def _run(
        self,
        request: GatewayRequest,
        timeout: float,  # noqa: ASYNC109  # 與 FakeProvider 介面一致
    ) -> FakeStep:
        step = await super()._run(request, timeout)
        if not self.entered.is_set():
            self.entered.set()
            await self.release.wait()
        return step


def _prompt(fake: FakeProvider, index: int) -> str:
    content = fake.requests[index].messages[0].content
    assert isinstance(content, str)
    return content


def _status_events(events: list[SseEvent], task_id: str) -> list[str]:
    return [
        e.data["payload"]["status"]
        for e in events
        if e.event == "task.status" and e.data["payload"]["task_id"] == task_id
    ]


# ---- 釐清 → 回覆 → 接續 ----


async def test_clarification_waits_for_reply_then_resumes(world: World) -> None:
    conversation = (
        await world.member.post(
            f"{PROJECTS}/{world.project_id}/conversations", {"title": "設備借用"}
        )
    ).json()["data"]
    upload = await world.member.client.post(
        f"{PROJECTS}/{world.project_id}/attachments",
        headers=world.member.headers,
        files={"file": ("借用單.png", png_bytes((16, 16)), "image/png")},
        data={"conversation_id": conversation["id"]},
    )
    attachment_id = upload.json()["data"]["id"]
    fake = FakeProvider(
        [
            FakeStep.reply("欄位：設備編號、借用日期", input_tokens=900),
            ask_step(QUESTIONS),
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
        ]
    )
    ticket = (await world.member.post(TICKET, {"project_id": world.project_id})).json()["data"]
    stream = await open_sse(
        world.app, f"/api/v1/projects/{world.project_id}/events?ticket={ticket['ticket']}"
    )
    try:
        with world.worker(fake):
            response = await world.generate(
                conversation_id=conversation["id"], attachment_ids=[attachment_id]
            )
            assert response.status_code == 202, response.text
            task = response.json()["data"]["task"]
            task_id, child_id = task["id"], task["children"][0]["id"]

            # 等待回覆：父任務、子任務、對話都是 waiting_user；Agent 訊息編號列出 5 題
            assert task["status"] == "waiting_user"
            assert task["children"][0]["status"] == "waiting_user"
            assert task["result"]["questions"] == QUESTIONS
            assert fake.calls == 2  # 圖片辨識＋選擇提問
            listing = (
                await world.member.get(f"{PROJECTS}/{world.project_id}/conversations")
            ).json()["data"]
            assert next(c for c in listing if c["id"] == conversation["id"])["status"] == (
                "waiting_user"
            )
            waiting = await stream.wait_for(
                lambda evs: "waiting_user" in _status_events(evs, task_id)
            )
            asked = [
                e.data["payload"]["message"]
                for e in waiting
                if e.event == "message.created" and e.data["payload"]["message"]["role"] == "agent"
            ]
            assert len(asked) == 1
            for number, question in enumerate(QUESTIONS, start=1):
                assert f"{number}. {question}" in asked[0]["content"]
            assert "waiting_user" in _status_events(waiting, child_id)

            # 指定錯的任務 → 409
            wrong = await world.say(conversation["id"], "答案", reply_to_task_id=str(uuid.uuid4()))
            assert wrong.status_code == 409

            # 在同一段對話回覆（不帶 reply_to_task_id）→ 任務接續完成
            reply = await world.say(
                conversation["id"], "1. 筆電 2. 部門主管 3. 14 天 4. 借用人 5. 不用"
            )
            assert reply.status_code == 201, reply.text
            assert reply.json()["data"]["task_id"] == task_id
            # 需求分析接續完成後停在確認文件閘門（#86）；確認並 continue 之後才跑完
            gate = await world.member.get(f"{TASKS}/{task_id}")
            assert gate.json()["data"]["result"]["waiting_reason"] == "confirm_documents"
            await confirm_and_continue(world.owner, task_id)
        events = await stream.wait_for(lambda evs: "succeeded" in _status_events(evs, task_id))
    finally:
        await stream.close()

    assert _status_events(events, task_id) == [
        "queued",
        "running",
        "waiting_user",
        "running",
        "waiting_user",  # 確認文件閘門（#86）
        "queued",
        "running",
        "succeeded",
    ]
    assert _status_events(events, child_id) == ["waiting_user", "queued"]
    # 已完成的步驟（圖片辨識）沒有重跑：只多了產生文件、更新摘要、四個 DSL 階段（#86）
    # 與架構設計（#52）七次呼叫
    assert fake.calls == 9
    prompt = _prompt(fake, 2)
    assert "你先前提出的釐清問題與使用者的回覆" in prompt
    assert "2. 誰可以核准借用？" in prompt and "部門主管" in prompt
    assert "幫我建一套設備管理系統" in prompt and "欄位：設備編號" in prompt

    detail = (await world.member.get(f"{TASKS}/{task_id}")).json()["data"]
    assert detail["status"] == "succeeded" and detail["children"][0]["status"] == "succeeded"
    assert detail["result"]["version"] == 1 and detail["result"]["clarification_rounds"] == 1
    executions = await _rows(
        world.database_url,
        select(AgentExecution.attempt, AgentExecution.status)
        .where(AgentExecution.task_id == uuid.UUID(child_id))
        .order_by(AgentExecution.attempt),
    )
    assert [(e.attempt, e.status) for e in executions] == [(1, "succeeded"), (2, "succeeded")]
    roles = [m["role"] for m in await world.messages(conversation["id"])]
    # 需求分析提問、回覆、需求分析摘要、閘門與 continue 的系統訊息（#86）、發布摘要（A11）、
    # 架構設計的合約摘要、QA 通過（A09，P5-b1 #75）
    assert roles == [
        "user",
        "agent",
        "user",
        "agent",
        "system",
        "system",
        "agent",
        "agent",
        "agent",
    ]
    [row] = await _rows(
        world.database_url,
        select(Conversation.status).where(Conversation.id == uuid.UUID(conversation["id"])),
    )
    assert row.status == "completed"


async def test_message_without_waiting_task_is_plain_supplement(world: World) -> None:
    with world.worker(
        FakeProvider([submit_step(), summary_step(), *generation_steps(), contract_step()])
    ):
        first = (await world.generate()).json()["data"]
        await confirm_and_continue(world.owner, first["task_id"])  # 任務跑完才算沒有等待中的任務
    response = await world.say(first["conversation_id"], "另外要能匯出報表")
    assert response.status_code == 201 and response.json()["data"]["task_id"] is None
    conflict = await world.say(first["conversation_id"], "回覆", reply_to_task_id=first["task_id"])
    assert conflict.status_code == 409


async def test_supplement_sent_while_running_is_in_next_input(world: World) -> None:
    world.app.state.enqueue_agent_task = lambda task_id: None  # 先不執行，自己控制時機
    first = (await world.generate()).json()["data"]
    conversation_id = first["conversation_id"]
    fake = _GatedProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
            submit_step("toolu_2"),
            summary_step(),
        ]
    )
    # 模型停住期間要送補充訊息：放寬 Gateway 的請求逾時（測試預設 5 秒），慢的 CI 才不會先逾時
    with world.worker(fake, ai_request_timeout_seconds=60.0):
        running = asyncio.create_task(run_task(uuid.UUID(first["task_id"])))
        await asyncio.wait_for(fake.entered.wait(), 30)  # 第一次執行已經在等模型回覆
        supplement = await world.say(conversation_id, "補充：借用要能指定取件地點")
        assert supplement.status_code == 201
        assert supplement.json()["data"]["task_id"] is None
        fake.release.set()
        assert await running == "waiting_user"  # 需求分析完成，停在確認文件閘門（#86）
        # 這次執行的輸入在補充之前就組好了
        assert "取件地點" not in _prompt(fake, 0)
        await confirm_and_continue(world.owner, first["task_id"])  # enqueue 仍是空操作
        assert await run_task(uuid.UUID(first["task_id"])) == "succeeded"
        del world.app.state.enqueue_agent_task
        second = await world.generate(conversation_id=conversation_id, request="再加上盤點")
    assert second.status_code == 202, second.text
    # 第一個任務用掉 0～6（產生文件、摘要、四個 DSL 階段、架構設計）
    prompt = _prompt(fake, 7)
    assert "補充：借用要能指定取件地點" in prompt and "再加上盤點" in prompt


# ---- 修改指令 ----


async def test_revision_creates_new_version_and_keeps_old(world: World) -> None:
    change = "- BUSINESS_RULES.md「核准」：報名改為需主管核准（新增 BR-002）"
    revised = submit_step(
        "toolu_rev",
        mode="revision",
        change_summary=change,
        business_rules="# 業務規則\n\n- BR-002 報名需主管核准",
        structured={
            **_structured(),
            "processes": [
                {"code": "signup", "name": "報名流程", "steps": ["報名", "主管核准", "完成"]}
            ],
        },
    )
    fake = FakeProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
            revised,
            summary_step("摘要 v2"),
            *generation_steps(),
            contract_step(change_summary="需求改版，仍全部由 DSL 涵蓋"),
        ]
    )
    with world.worker(fake):
        first = (await world.generate(request="幫我建一套教育訓練管理系統")).json()["data"]
        await confirm_and_continue(world.owner, first["task_id"])
        response = await world.generate(
            conversation_id=first["conversation_id"], request="把報名改成要主管核准"
        )
        assert response.status_code == 202, response.text
        second_id = response.json()["data"]["task_id"]
        await confirm_and_continue(world.owner, second_id)
        second = (await world.member.get(f"{TASKS}/{second_id}")).json()["data"]
    result = second["result"]
    assert result["version"] == 2 and result["mode"] == "revision"
    assert result["change_summary"] == change

    # 輸入含上一版五份文件與結構化 JSON（第一個任務用掉 0～6）
    prompt = _prompt(fake, 7)
    assert "本對話目前的文件（v1）" in prompt and "BR-001 借用超過 7 天需主管核准" in prompt
    assert "REQUIREMENTS.json v1" in prompt

    # v1 保留、v2 的 supersedes_id 指向 v1；結構化 JSON 同步更新
    everything = await world.specs(conversation_id=first["conversation_id"], latest="false")
    assert len(everything) == 12 + 2  # 兩版需求文件＋兩版服務合約（#52）
    by_key = {(s["document_type"], s["version"]): s for s in everything}
    assert by_key[("prd", 2)]["supersedes_id"] == by_key[("prd", 1)]["id"]
    assert by_key[("prd", 1)]["supersedes_id"] is None
    v2_json = (await world.member.get(f"{SPECS}/{by_key[('structured', 2)]['id']}")).json()
    assert v2_json["data"]["structured"]["processes"][0]["code"] == "signup"
    v1_json = (await world.member.get(f"{SPECS}/{by_key[('structured', 1)]['id']}")).json()
    assert v1_json["data"]["structured"]["processes"][0]["code"] == "borrow_flow"
    v2_rules = (await world.member.get(f"{SPECS}/{by_key[('business_rules', 2)]['id']}")).json()
    assert "BR-002" in v2_rules["data"]["content"]

    agent_messages = [
        m["content"]
        for m in await world.messages(first["conversation_id"])
        if m["role"] == "agent" and m["agent_code"] == "A02"
    ]
    assert "這一版改了什麼" in agent_messages[-1] and "BR-002" in agent_messages[-1]
    assert "v2，上一版 v1" in agent_messages[-1]


def _structured() -> dict[str, Any]:
    from jb_one_agents.testing import sample_requirements

    value: dict[str, Any] = sample_requirements()["structured"]
    return value


# ---- 確認 ----


async def test_confirm_permissions_and_single_confirmed_version(world: World) -> None:
    fake = FakeProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
            submit_step("toolu_2"),
            summary_step(),
        ]
    )
    with world.worker(fake):
        first = (await world.generate()).json()["data"]
        # v1 的六份文件在 continue 前已由 Owner 確認（#86）；第二個任務停在確認文件閘門，
        # 所以 v2 文件是 draft、合約只有 v1
        await confirm_and_continue(world.owner, first["task_id"])
        await world.generate(conversation_id=first["conversation_id"], request="再加盤點")
    prd = {s["version"]: s for s in await world.specs(type="prd", latest="false")}
    v1, v2 = prd[1]["id"], prd[2]["id"]

    assert (await world.member.post(f"{SPECS}/{v1}/confirm", {})).status_code == 403
    assert (await world.auditor.post(f"{SPECS}/{v1}/confirm", {})).status_code == 403
    assert (await world.outsider.post(f"{SPECS}/{v1}/confirm", {})).status_code == 404

    confirmed = await world.owner.post(f"{SPECS}/{v1}/confirm", {})
    assert confirmed.status_code == 200, confirmed.text
    data = confirmed.json()["data"]
    assert data["status"] == "confirmed" and data["confirmed_by"] == str(world.owner.id)
    again = await world.owner.post(f"{SPECS}/{v1}/confirm", {})
    assert again.status_code == 200 and again.json()["data"]["status"] == "confirmed"

    # 管理者確認 v2：v1 自動改成 superseded，同類型只剩一份 confirmed
    newer = await world.admin.post(f"{SPECS}/{v2}/confirm", {})
    assert newer.status_code == 200, newer.text
    statuses = {s["version"]: s["status"] for s in await world.specs(type="prd", latest="false")}
    assert statuses == {1: "superseded", 2: "confirmed"}
    only = await world.specs(type="prd", status="confirmed")
    assert [s["id"] for s in only] == [v2]
    assert {s["document_type"] for s in await world.specs(status="draft")} == {
        "srs",
        "user_stories",
        "acceptance_criteria",
        "business_rules",
        "structured",
        "service_contract",  # 架構設計的合約 v1（#52；第二個任務還沒到架構設計）
    }
    assert {s["version"] for s in await world.specs(version=1)} == {1}
    assert len(await world.specs(version=1)) == 7  # 六份需求文件＋合約 v1
    # 預設仍只列每種文件最新版（合約只有 v1）
    assert {(s["document_type"], s["version"]) for s in await world.specs()} == {
        ("prd", 2),
        ("srs", 2),
        ("user_stories", 2),
        ("acceptance_criteria", 2),
        ("business_rules", 2),
        ("structured", 2),
        ("service_contract", 1),
    }

    audits = await _rows(
        world.database_url,
        select(AuditLog.action, AuditLog.resource_id).where(
            AuditLog.action == "specification.confirm", AuditLog.resource_id.in_([v1, v2])
        ),
    )
    assert sorted(a.resource_id for a in audits) == sorted([v1, v2])


# ---- 專案上下文 ----


async def test_context_over_limit_trims_old_messages_and_resummarizes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = (
        await world.member.post(f"{PROJECTS}/{world.project_id}/conversations", {"title": "長對話"})
    ).json()["data"]
    for n in range(4):
        response = await world.say(conversation["id"], f"舊訊息{n}：" + "借用規則細節" * 300)
        assert response.status_code == 201
    fake = FakeProvider(
        [
            FakeStep.reply("重摘要：設備借用、主管核准、逾期通知"),
            submit_step(),
            summary_step("任務完成後的摘要"),
            *generation_steps(),
            contract_step(),
        ]
    )
    monkeypatch.setenv("AI_CONTEXT_MAX_TOKENS", "5000")
    with world.worker(fake):
        response = await world.generate(
            conversation_id=conversation["id"], request="最新需求：加上盤點功能"
        )
        assert response.status_code == 202, response.text
        task_id = response.json()["data"]["task_id"]
        await confirm_and_continue(world.owner, task_id)
        task = (await world.member.get(f"{TASKS}/{task_id}")).json()["data"]
    assert task["status"] == "succeeded"

    resummarize, prompt = _prompt(fake, 0), _prompt(fake, 1)
    assert fake.requests[0].tools == [] and "舊訊息0" in resummarize
    assert "舊訊息0" not in prompt
    assert "重摘要：設備借用、主管核准、逾期通知" in prompt
    assert "最新需求：加上盤點功能" in prompt and "則訊息已省略" in prompt
    assert [t.name for t in fake.requests[1].tools] == [
        "submit_requirements",
        ASK_TOOL_NAME,
        "answer_question",
    ]

    context = (await world.member.get(f"{PROJECTS}/{world.project_id}/context")).json()["data"]
    assert context["summary"] == "任務完成後的摘要"
    assert context["source_task_id"] == response.json()["data"]["task_id"]
    assert context["token_estimate"] > 0 and context["summary_max_tokens"] == 800
    assert {d["document_type"] for d in context["documents"]} >= {"prd", "structured"}


async def test_context_refresh_updates_summary(world: World) -> None:
    empty = await world.member.get(f"{PROJECTS}/{world.project_id}/context")
    assert empty.status_code == 200
    assert empty.json()["data"]["summary"] == "" and empty.json()["data"]["updated_at"] is None
    assert (await world.outsider.get(f"{PROJECTS}/{world.project_id}/context")).status_code == 404

    with world.worker(FakeProvider([submit_step(), summary_step("第一版摘要"), contract_step()])):
        await world.generate()
    fake = FakeProvider([FakeStep.reply("重新整理後的摘要：設備借用與盤點")])
    world.app.state.ai_gateway.set_provider(fake)
    refresh = f"{PROJECTS}/{world.project_id}/context/refresh"
    assert (await world.auditor.post(refresh, {})).status_code == 403
    response = await world.member.post(refresh, {})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["summary"] == "重新整理後的摘要：設備借用與盤點"
    assert data["source_task_id"] is None and data["updated_at"] is not None
    request = fake.requests[0]
    assert request.metadata.agent_code == "A02" and request.metadata.user_id == world.member.id
    sent = _prompt(fake, 0)
    assert "第一版摘要" in sent and "PRD.md v1" in sent and "幫我建一套設備管理系統" in sent

    [row] = await _rows(
        world.database_url,
        select(ProjectContext.summary, ProjectContext.updated_by).where(
            ProjectContext.project_id == uuid.UUID(world.project_id)
        ),
    )
    assert row.summary == data["summary"] and row.updated_by == world.member.id
    audits = await _rows(
        world.database_url,
        select(AuditLog.user_id).where(
            AuditLog.action == "project_context.refresh", AuditLog.resource_id == world.project_id
        ),
    )
    assert [a.user_id for a in audits] == [world.member.id]

    world.app.state.ai_gateway.set_provider(FakeProvider(default=FakeStep.error(503)))
    failed = await world.member.post(refresh, {})
    assert failed.status_code == 503
    still = (await world.member.get(f"{PROJECTS}/{world.project_id}/context")).json()["data"]
    assert still["summary"] == data["summary"]


async def test_documents_table_rejects_two_confirmed(world: World) -> None:
    with world.worker(FakeProvider([submit_step(), summary_step(), contract_step()])):
        await world.generate()
    [spec] = await world.specs(type="prd")
    engine = create_async_engine(world.database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(Specification)
                .where(Specification.id == uuid.UUID(spec["id"]))
                .values(status="confirmed")
            )
        with pytest.raises(Exception, match="uq_specifications_confirmed_project_type"):
            async with engine.begin() as conn:
                row = (
                    await conn.execute(
                        select(Specification).where(Specification.id == uuid.UUID(spec["id"]))
                    )
                ).one()
                await conn.execute(
                    insert(Specification).values(
                        project_id=row.project_id,
                        conversation_id=None,
                        document_type="prd",
                        content="另一份",
                        version=99,
                        status="confirmed",
                    )
                )
    finally:
        await engine.dispose()


async def test_reply_without_free_slot_queues_then_resumes(world: World) -> None:
    """接續執行也要取執行名額（#29）：滿了父任務改回 queued 排隊，有名額後從 checkpoint 接續。"""
    prefix = f"jb-one-test:tasks:{uuid.uuid4().hex}"
    running_key = f"{prefix}:running"
    fake = FakeProvider(
        [
            ask_step(QUESTIONS[:2]),
            submit_step(),
            summary_step(),
            *generation_steps(),
            contract_step(),
        ]
    )
    redis = Redis.from_url(world.redis_url, decode_responses=True)
    try:
        with world.worker(fake, max_concurrent_tasks=1, task_key_prefix=prefix):
            data = (await world.generate()).json()["data"]
            task_id = data["task_id"]
            assert data["task"]["status"] == "waiting_user"
            await redis.zadd(running_key, {str(uuid.uuid4()): time.time() + 3600})  # 名額被占滿
            reply = await world.say(data["conversation_id"], "1. 筆電 2. 主管")
            assert reply.status_code == 201
            queued = (await world.member.get(f"{TASKS}/{task_id}")).json()["data"]
            assert queued["status"] == "queued" and queued["result"]["queue_position"] == 1
            assert queued["children"][0]["status"] == "queued"
            assert fake.calls == 1
            [row] = await _rows(
                world.database_url,
                select(Conversation.status).where(
                    Conversation.id == uuid.UUID(data["conversation_id"])
                ),
            )
            assert row.status == "open"

            await redis.delete(running_key)
            assert await run_task(uuid.UUID(task_id)) == "waiting_user"  # 確認文件閘門（#86）
            await confirm_and_continue(world.owner, task_id)
            done = (await world.member.get(f"{TASKS}/{task_id}")).json()["data"]
            assert done["status"] == "succeeded"
    finally:
        await redis.delete(running_key)
        await redis.aclose()
    assert fake.calls == 8  # 提問、產生文件、摘要、四個 DSL 階段、架構設計
    assert "1. 筆電 2. 主管" in _prompt(fake, 1)
