"""Metadata 生成流程（P3-f #86）：確認文件閘門 → 四個 DSL 階段 → 組裝版本 → 部署到測試環境。

連真的 PostgreSQL／Redis；模型一律用 FakeProvider；呼叫 runtime 內部介面的 HTTP 換成假的
（`task_helpers.runtime_ok()`：dry-run 回 planned、正式部署回 applied）；Celery 用 eager 模式。
身分：owner（專案 Owner）、member（專案成員，發起任務）。
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import GENERAL_USER
from app.models import (
    Agent,
    AgentTask,
    Application,
    AppVersion,
    Conversation,
    Deployment,
    QaRun,
    TaskEvent,
)
from jb_one_agents.agents.qa import CaseOutcome
from jb_one_agents.testing import sample_fragments
from jb_one_llm.testing import FakeProvider, FakeStep
from tests.application_helpers import application_of, make_version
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
    agent_worker,
    capture_app,
    confirm_and_continue,
    contract_step,
    generation_steps,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

REQUEST = "幫我建 IT 需求單系統，員工送出需求、主管核准、資訊中心處理"
METADATA_STAGES = ["app_skeleton", "data_model", "ui", "workflow", "app_release"]
DSL_STAGES = ["app_skeleton", "data_model", "ui", "workflow"]
CODE_STAGES = ["database", "backend", "frontend", "build", "deployment"]
EXPECTED_KINDS = ["app_skeleton", "data_model", "pages", "approvals"]


@dataclass
class World:
    database_url: str
    redis_url: str
    root: Path
    app: FastAPI
    owner: Actor
    member: Actor
    project: dict[str, Any]
    app_code: str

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

    def script(self, *extra: FakeStep) -> FakeProvider:
        """需求分析（2 次模型呼叫）＋四個 DSL 階段＋服務合約（沒有服務）。"""
        return FakeProvider(
            [submit_step(), summary_step(), *generation_steps(self.app_code), *extra]
        )

    async def generate(self, **body: Any) -> dict[str, Any]:
        response = await self.member.post(
            GENERATE, {"project_id": self.project_id, "request": REQUEST, **body}
        )
        assert response.status_code == 202, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def task(self, task_id: str) -> dict[str, Any]:
        response = await self.member.get(f"{TASKS}/{task_id}")
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        response = await self.member.get(f"/api/v1/conversations/{conversation_id}/messages")
        data: list[dict[str, Any]] = response.json()["data"]
        return data

    async def events(self, task_id: str) -> list[tuple[str, dict[str, Any]]]:
        tree = select(AgentTask.id).where(
            (AgentTask.id == uuid.UUID(task_id)) | (AgentTask.parent_task_id == uuid.UUID(task_id))
        )
        rows = await _rows(
            self.database_url,
            select(TaskEvent.event_type, TaskEvent.payload)
            .where(TaskEvent.task_id.in_(tree))
            .order_by(TaskEvent.id),
        )
        return [(row.event_type, row.payload) for row in rows]

    async def application(self) -> Application:
        [row] = await _scalars(
            self.database_url,
            select(Application).where(Application.project_id == uuid.UUID(self.project_id)),
        )
        assert isinstance(row, Application)
        return row

    async def versions(self) -> list[AppVersion]:
        return await _scalars(
            self.database_url,
            select(AppVersion)
            .where(AppVersion.application_id == (await self.application()).id)
            .order_by(AppVersion.version),
        )

    async def deployments(self) -> list[Deployment]:
        return await _scalars(
            self.database_url,
            select(Deployment)
            .where(Deployment.application_id == (await self.application()).id)
            .order_by(Deployment.created_at),
        )

    async def conversation_status(self, conversation_id: str) -> str:
        [row] = await _rows(
            self.database_url,
            select(Conversation.status).where(Conversation.id == uuid.UUID(conversation_id)),
        )
        return str(row.status)


async def _rows(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(stmt)).all())
    finally:
        await engine.dispose()


async def _scalars(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            return list((await session.scalars(stmt)).all())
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
        project = await make_project(owner, "IT 需求單專案")
        added = await add_member(owner, str(project["id"]), member.account)
        assert added.status_code == 201, added.text
        application = await application_of(owner, project)
        yield World(db, redis_url, tmp_path, apps[0], owner, member, project, application["code"])


def _stages(task: dict[str, Any]) -> dict[str, str]:
    return {child["stage"]: child["status"] for child in task["children"]}


def _child(task: dict[str, Any], stage: str) -> dict[str, Any]:
    child: dict[str, Any] = next(c for c in task["children"] if c["stage"] == stage)
    return child


def _requests_text(fake: FakeProvider) -> list[str]:
    return [request.model_dump_json() for request in fake.requests]


# ---- 1. continue 前不排生成 ----


async def test_gate_stops_after_requirement_and_does_not_schedule_generation(world: World) -> None:
    fake = world.script(contract_step())
    with world.worker(fake):
        data = await world.generate()
    task = data["task"]

    assert task["status"] == "waiting_user"
    assert task["result"]["waiting_reason"] == "confirm_documents"
    assert task["result"]["waiting_stage"] == "requirement"
    assert task["result"]["documents_version"] == 1
    assert len(task["result"]["documents"]) == 6
    stages = _stages(task)
    assert stages["requirement"] == "succeeded"
    assert [stages[key] for key in METADATA_STAGES] == ["queued"] * 5
    assert stages["architecture"] == "queued"
    assert fake.calls == 2  # 只有需求分析（產文件＋更新摘要），沒有排任何生成階段

    # 對話：最後一則是系統訊息，狀態是 waiting_user（先發訊息、再設狀態）
    messages = await world.messages(data["conversation_id"])
    assert messages[-1]["role"] == "system"
    assert "需求文件 v1 已產出" in messages[-1]["content"]
    assert "開始生成應用" in messages[-1]["content"]
    assert await world.conversation_status(data["conversation_id"]) == "waiting_user"

    # 事件：父任務 waiting_user（帶 waiting_reason）；沒有任何 Metadata 階段開始
    events = await world.events(data["task_id"])
    parent = [
        p
        for kind, p in events
        if kind == "task.status" and p["parent_task_id"] is None and p["status"] == "waiting_user"
    ]
    assert parent and parent[-1]["waiting_reason"] == "confirm_documents"
    started = [p["stage"] for kind, p in events if kind == "stage.started"]
    assert started == ["requirement"]

    # 還沒有任何版本與部署
    assert await world.versions() == []
    assert await world.deployments() == []


async def test_reply_during_gate_reruns_requirement_and_returns_to_gate(world: World) -> None:
    fake = FakeProvider([submit_step(), summary_step(), submit_step("toolu_2"), summary_step()])
    with world.worker(fake):
        data = await world.generate()
        reply = await world.member.post(
            f"/api/v1/conversations/{data['conversation_id']}/messages",
            {"content": "再加一個欄位：希望完成日期", "reply_to_task_id": data["task_id"]},
        )
        assert reply.status_code in (200, 201, 202), reply.text
        task = await world.task(data["task_id"])

    # 同一個任務重跑需求分析、產新版文件（v2），再停回閘門；Metadata 階段仍沒有開始
    assert task["status"] == "waiting_user"
    assert task["result"]["waiting_reason"] == "confirm_documents"
    assert task["result"]["documents_version"] == 2
    assert fake.calls == 4
    stages = _stages(task)
    assert stages["requirement"] == "succeeded"
    assert [stages[key] for key in METADATA_STAGES] == ["queued"] * 5
    assert await world.conversation_status(data["conversation_id"]) == "waiting_user"


# ---- 2. 確認並 continue → 跑完四階段、發布、部署 ----


async def test_confirm_and_continue_generates_and_deploys(world: World) -> None:
    fake = world.script(contract_step())
    fragments = sample_fragments(world.app_code)
    with world.worker(fake) as runtime:
        data = await world.generate()
        task_id, conversation_id = data["task_id"], data["conversation_id"]
        response = await confirm_and_continue(world.owner, task_id)
        assert response.json()["data"]["status"] in ("queued", "running", "succeeded")
        task = await world.task(task_id)

    assert task["status"] == "succeeded", task["error"]
    stages = _stages(task)
    assert [stages[key] for key in METADATA_STAGES] == ["succeeded"] * 5
    assert stages["architecture"] == "succeeded"
    assert stages["backend"] == stages["frontend"] == "skipped"
    # 測試階段（P5-b1 #75）：程式碼階段全部 skipped，接在架構設計之後對測試版本跑 QA
    assert stages["testing"] == "succeeded"
    # 片段與產出卡留在子任務，不合併進父任務
    assert "dsl_fragment" not in task["result"] and "artifact" not in task["result"]
    skeleton = _child(task, "app_skeleton")
    assert (
        skeleton["result"]["dsl_fragment"]["app"]["name"]
        == fragments["app_skeleton"]["app"]["name"]
    )
    assert skeleton["result"]["mode"] == "new"
    assert skeleton["result"]["artifact"]["kind"] == "app_skeleton"

    # 版本、部署、應用
    [version] = await world.versions()
    assert (version.version, version.status) == (1, "deployed")
    assert version.dsl["app"]["code"] == world.app_code
    assert version.source_task_id == uuid.UUID(task_id)
    assert version.source_specification_id is not None
    [deployment] = await world.deployments()
    assert deployment.status == "succeeded" and deployment.app_version_id == version.id
    assert deployment.environment == "test"
    application = await world.application()
    assert application.test_version_id == version.id
    assert application.status == "testing"
    assert application.name == fragments["app_skeleton"]["app"]["name"]
    assert [bool(r.get("dry_run")) for r in runtime.requests] == [True, False]

    # release 子任務結果
    release = _child(task, "app_release")["result"]
    assert release["app_version"] == 1 and release["app_version_id"] == str(version.id)
    assert release["deployment_id"] == str(deployment.id)
    assert release["app_code"] == world.app_code
    assert release["app_url"] == f"/apps/{world.app_code}/test"
    assert release["artifact"]["kind"] == "app_version"
    assert release["artifact"]["link"] == f"/apps/{world.app_code}/test"

    # QA：triggered_by=agent、task_id＝測試子任務，版本的 qa_status 寫成 passed
    testing = _child(task, "testing")
    assert testing["agent_code"] == "A09" and testing["result"]["qa_status"] == "passed"
    assert testing["result"]["qa_url"].endswith(f"run={testing['result']['qa_run_id']}")
    assert (await world.versions())[0].qa_status == "passed"
    [qa_run] = await _scalars(
        world.database_url, select(QaRun).where(QaRun.application_id == application.id)
    )
    assert qa_run.triggered_by == "agent" and str(qa_run.task_id) == testing["id"]
    assert qa_run.status == "passed" and qa_run.summary["total"] > 0

    # 對話裡有發布階段（A11）的 Agent 訊息，含版本與測試環境連結；之後是架構設計（A03）與 QA（A09）
    agent_messages = [m for m in await world.messages(conversation_id) if m["role"] == "agent"]
    assert [m["agent_code"] for m in agent_messages][-3:] == ["A11", "A03", "A09"]
    release_message = agent_messages[-3]["content"]
    assert "v1" in release_message and f"/apps/{world.app_code}" in release_message

    # SSE 序列：四個階段與 release 的 started／completed，四張產出卡＋release 的產出卡
    events = await world.events(task_id)
    for stage in METADATA_STAGES:
        assert ("stage.started", stage) in [(k, p["stage"]) for k, p in events if "stage" in p]
        assert ("stage.completed", stage) in [(k, p["stage"]) for k, p in events if "stage" in p]
    artifacts = [p for kind, p in events if kind == "artifact.created"]
    assert [p["artifact"]["kind"] for p in artifacts] == [*EXPECTED_KINDS, "app_version"]
    assert [p["stage"] for p in artifacts] == METADATA_STAGES
    assert artifacts[0]["parent_task_id"] == task_id and artifacts[0]["conversation_id"]
    for stage in METADATA_STAGES:
        completed = next(
            i for i, (k, p) in enumerate(events) if k == "stage.completed" and p["stage"] == stage
        )
        created = next(
            i for i, (k, p) in enumerate(events) if k == "artifact.created" and p["stage"] == stage
        )
        assert created == completed + 1  # stage.completed 之後緊接著 artifact.created
    assert await world.conversation_status(conversation_id) == "completed"
    qa_events = [(k, p) for k, p in events if k.startswith("qa.")]
    assert qa_events[0][0] == "qa.started" and qa_events[-1][0] == "qa.completed"
    started = [
        i for i, (k, p) in enumerate(events) if k == "stage.started" and p["stage"] == "testing"
    ]
    assert started and events.index(qa_events[0]) > started[0]


async def test_qa_failure_fails_task_but_app_stays_deployed(world: World) -> None:
    """QA 有權限案例沒過：測試子任務與父任務 failed（qa_failed），應用已在測試環境。"""

    def outcome(spec: Any) -> CaseOutcome:
        if spec.type == "permission":
            return CaseOutcome("failed", "預期 HTTP 403，實際 200")
        return CaseOutcome("passed")

    fake = world.script(contract_step())
    with world.worker(fake, qa_outcome=outcome):
        data = await world.generate()
        task_id = data["task_id"]
        await confirm_and_continue(world.owner, task_id)
        task = await world.task(task_id)

    assert task["status"] == "failed"
    assert task["error"]["code"] == "qa_failed" and task["error"]["detail_code"] == "QA_FAILED"
    assert task["error"]["stage"] == "testing"
    testing = _child(task, "testing")
    assert testing["status"] == "failed"
    summary = testing["result"]["qa_summary"]
    assert summary["by_type"]["permission"]["failed"] == summary["failed"] > 0
    assert testing["result"]["qa_status"] == "failed"
    titles = [c["title"] for c in summary["failed_cases"]]
    assert titles and titles[0] in task["error"]["message"]
    assert testing["result"]["qa_url"] in task["error"]["message"]
    # 應用已經部署到測試環境（可以試用），只是 QA 沒過、不能申請發布
    [version] = await world.versions()
    application = await world.application()
    assert application.test_version_id == version.id and version.qa_status == "failed"


# ---- 3. 片段不合格一次 → 第二次合格 ----


def _bad_data_model(app_code: str) -> dict[str, Any]:
    fragment = copy.deepcopy(sample_fragments(app_code)["data_model"])
    fragment["entities"][0]["code"] = "Bad Code!"
    return fragment


async def test_invalid_fragment_is_fed_back_and_resubmitted(world: World) -> None:
    from jb_one_agents.agents.database.dsl import SUBMIT_DATA_MODEL_TOOL_NAME

    steps = generation_steps(world.app_code)
    bad = FakeStep.reply(
        "",
        tool_calls=[("toolu_bad", SUBMIT_DATA_MODEL_TOOL_NAME, _bad_data_model(world.app_code))],
    )
    fake = FakeProvider(
        [submit_step(), summary_step(), steps[0], bad, steps[1], *steps[2:], contract_step()]
    )
    with world.worker(fake):
        data = await world.generate()
        await confirm_and_continue(world.owner, data["task_id"])
        task = await world.task(data["task_id"])

    assert task["status"] == "succeeded", task["error"]
    model = _child(task, "data_model")["result"]
    assert model["attempts"] == 2
    # 第二次呼叫 A05 時，上一次不合格的 tool_result（is_error）帶著出錯的 JSON 路徑
    retry_request = next(r for r in fake.requests if "toolu_bad" in r.model_dump_json())
    text = retry_request.model_dump_json()
    assert "is_error" in text and "$.entities[0]" in text


# ---- 4. 一直不合格 → failed、dsl_invalid ----


async def test_invalid_fragment_over_limit_fails_with_dsl_invalid(world: World) -> None:
    from jb_one_agents.agents.database.dsl import SUBMIT_DATA_MODEL_TOOL_NAME

    steps = generation_steps(world.app_code)
    bad = [
        FakeStep.reply(
            "",
            tool_calls=[
                (f"toolu_bad{i}", SUBMIT_DATA_MODEL_TOOL_NAME, _bad_data_model(world.app_code))
            ],
        )
        for i in range(12)
    ]
    fake = FakeProvider([submit_step(), summary_step(), steps[0], *bad])
    with world.worker(fake):
        data = await world.generate()
        await confirm_and_continue(world.owner, data["task_id"])
        task = await world.task(data["task_id"])

    assert task["status"] == "failed"
    stages = _stages(task)
    assert stages["app_skeleton"] == "succeeded" and stages["data_model"] == "failed"
    assert stages["ui"] == stages["workflow"] == stages["app_release"] == "queued"
    error = task["error"]
    assert error["code"] == "dsl_invalid" and error["detail_code"] == "AI_DSL_INVALID"
    assert "$.entities[0]" in error["message"]
    assert error["suggestion"]
    assert await world.versions() == []  # 沒有走到發布


# ---- 5. 修改：同一對話第二個任務 ----


async def test_revision_uses_previous_dsl_and_creates_v2(world: World) -> None:
    fragments = sample_fragments(world.app_code)
    codes = [
        *(page["code"] for page in fragments["ui"]["pages"]),
        *(
            field["code"]
            for entity in fragments["data_model"]["entities"]
            for field in entity["fields"]
        ),
    ]
    fake = world.script(contract_step())
    with world.worker(fake):
        first = await world.generate()
        await confirm_and_continue(world.owner, first["task_id"])
        assert (await world.task(first["task_id"]))["status"] == "succeeded"

        fake.script.extend(
            [
                submit_step(),
                summary_step(),
                *generation_steps(world.app_code),
                # 同對話已有合約 v1：這次是修改版，change_summary 必填
                contract_step(change_summary="加一個欄位，仍全部由 DSL 涵蓋"),
            ]
        )
        second = await world.generate(
            conversation_id=first["conversation_id"], request="再加一個欄位，其他不變"
        )
        assert second["task"]["status"] == "waiting_user"
        await confirm_and_continue(world.owner, second["task_id"])
        task = await world.task(second["task_id"])

    assert task["status"] == "succeeded", task["error"]
    assert _child(task, "app_skeleton")["result"]["mode"] == "revision"
    # 送給 A03（應用架構）的 prompt：第一次沒有上一版 DSL，修改時含上一版的頁面與欄位代碼
    skeleton_requests = [t for t in _requests_text(fake) if "submit_app_skeleton" in t]
    assert len(skeleton_requests) == 2
    only_in_dsl = [code for code in codes if f'"{code}"' not in skeleton_requests[0]]
    assert only_in_dsl and all(code in skeleton_requests[1] for code in only_in_dsl)

    v1, v2 = await world.versions()
    assert (v1.status, v2.version, v2.status) == ("superseded", 2, "deployed")
    deployments = await world.deployments()
    assert [d.status for d in deployments] == ["succeeded", "succeeded"]
    application = await world.application()
    assert application.test_version_id == v2.id
    assert _child(task, "app_release")["result"]["app_version"] == 2


# ---- 6. dry-run 回 rejected ----


async def test_destructive_dry_run_rejects_version_and_fails_task(world: World) -> None:
    fake = world.script(contract_step())
    destructive = [
        {
            "entity": "it_request",
            "field": "title",
            "code": "field_removed",
            "message": "欄位 title 在新版本被移除",
            "suggestion": "改成新增欄位、保留 title",
        }
    ]
    with world.worker(fake) as runtime:
        first = await world.generate()
        await confirm_and_continue(world.owner, first["task_id"])
        assert (await world.task(first["task_id"]))["status"] == "succeeded"

        fake.script.extend(
            [
                submit_step(),
                summary_step(),
                *generation_steps(world.app_code),
                # 同對話已有合約 v1：這次是修改版，change_summary 必填
                contract_step(change_summary="加一個欄位，仍全部由 DSL 涵蓋"),
            ]
        )
        runtime.destructive = destructive
        second = await world.generate(
            conversation_id=first["conversation_id"], request="把需求單的標題拿掉"
        )
        await confirm_and_continue(world.owner, second["task_id"])
        task = await world.task(second["task_id"])
        runtime.destructive = []

    assert task["status"] == "failed"
    assert _stages(task)["app_release"] == "failed"
    error = task["error"]
    assert error["code"] == "deploy_rejected" and error["detail_code"] == "APP_DEPLOY_REJECTED"
    assert "it_request.title" in error["message"] and "保留 title" in error["message"]
    v1, v2 = await world.versions()
    assert (v1.status, v2.status) == ("deployed", "rejected")
    assert len(await world.deployments()) == 1  # 被擋下就不建部署
    application = await world.application()
    assert application.test_version_id == v1.id


async def test_runtime_unavailable_fails_with_deploy_failed(world: World) -> None:
    fake = world.script(contract_step())
    with world.worker(fake) as runtime:
        runtime.unavailable = True
        data = await world.generate()
        await confirm_and_continue(world.owner, data["task_id"])
        task = await world.task(data["task_id"])

    assert task["status"] == "failed"
    assert task["error"]["code"] == "deploy_failed"
    assert task["error"]["detail_code"] == "APP_RUNTIME_UNAVAILABLE"
    assert _stages(task)["app_release"] == "failed"
    application = await world.application()
    assert application.test_version_id is None


async def test_retry_after_deploy_failure_reuses_documents_and_fragments(world: World) -> None:
    """發布失敗後「重新執行」：父任務 result 被清掉，仍從需求子任務讀到文件、不重跑 DSL 階段。"""
    fake = world.script(contract_step())
    with world.worker(fake) as runtime:
        runtime.unavailable = True
        data = await world.generate()
        await confirm_and_continue(world.owner, data["task_id"])
        assert (await world.task(data["task_id"]))["status"] == "failed"
        calls_before_retry = fake.calls
        runtime.unavailable = False
        response = await world.member.post(f"{TASKS}/{data['task_id']}/retry", {})
        assert response.status_code in (200, 202), response.text
        task = await world.task(data["task_id"])

    assert task["status"] == "succeeded", task.get("error")
    stages = _stages(task)
    assert stages["app_release"] == "succeeded"
    # DSL 階段沒有重跑：重新執行只多了服務合約那一次模型呼叫
    assert fake.calls == calls_before_retry + 1
    versions = await world.versions()
    assert [v.version for v in versions] == [1, 2]
    application = await world.application()
    assert application.test_version_id == versions[-1].id


async def test_release_supersedes_deployment_waiting_for_secrets(world: World) -> None:
    """生成流程部署前，同應用還在「等待憑證」的舊部署要被取代（不然補齊憑證後會把舊版蓋回）。"""
    application = await world.application()
    old_version = await make_version(
        world.database_url, {"id": str(application.id), "code": application.code}
    )
    engine = create_async_engine(world.database_url)
    try:
        async with AsyncSession(engine) as session:
            waiting = Deployment(
                application_id=application.id,
                app_version_id=old_version,
                environment="test",
                status="waiting_secrets",
                triggered_by="agent",
                log=[],
            )
            session.add(waiting)
            await session.flush()
            waiting_id = waiting.id
            await session.commit()
    finally:
        await engine.dispose()

    fake = world.script(contract_step())
    with world.worker(fake):
        data = await world.generate()
        await confirm_and_continue(world.owner, data["task_id"])
        task = await world.task(data["task_id"])

    assert task["status"] == "succeeded", task.get("error")
    deployments = {d.id: d for d in await world.deployments()}
    old = deployments[waiting_id]
    assert old.status == "failed"
    assert old.log[-1]["event"] == "superseded" and old.log[-1]["error_code"] == "SUPERSEDED"
    [new] = [d for d in deployments.values() if d.id != waiting_id]
    assert new.status == "succeeded"
    assert (await world.application()).test_version_id == new.app_version_id


async def test_release_timeout_aborts_deployment_instead_of_leaving_it_running(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """發布階段的逾時＝A11 的逾時＋建置總時限；逾時時部署標成 failed，不會卡在 running。"""
    import jb_one_worker.app_release_runtime as release_runtime

    async def hang(deployment_id: uuid.UUID) -> str:
        await asyncio.sleep(60)
        return "succeeded"

    monkeypatch.setattr(release_runtime, "run_deployment", hang)
    engine = create_async_engine(world.database_url)
    try:
        async with engine.begin() as conn:
            original = (
                await conn.execute(select(Agent.timeout_seconds).where(Agent.code == "A11"))
            ).scalar_one()
            await conn.execute(update(Agent).where(Agent.code == "A11").values(timeout_seconds=1))
        try:
            fake = world.script()
            with world.worker(fake, worker_settings={"code_build_total_timeout_seconds": 1}):
                data = await world.generate()
                await confirm_and_continue(world.owner, data["task_id"])
                task = await world.task(data["task_id"])
        finally:
            async with engine.begin() as conn:
                await conn.execute(
                    update(Agent).where(Agent.code == "A11").values(timeout_seconds=original)
                )
    finally:
        await engine.dispose()

    assert task["status"] == "failed"
    release = _child(task, "app_release")
    assert release["status"] == "failed"
    assert release["timeout_seconds"] == 2  # A11 的 1 秒＋建置總時限 1 秒
    assert task["error"]["code"] == "timeout"
    [deployment] = await world.deployments()
    assert deployment.status == "failed"
    assert deployment.log[-1]["event"] == "aborted"
    assert deployment.log[-1]["error_code"] == "DEPLOY_ABORTED"
    assert (await world.application()).test_version_id is None


# ---- 7. 合約沒有服務 → 後端、前端 skipped ----


async def test_contract_without_services_skips_code_stages(world: World) -> None:
    fake = world.script(contract_step())
    with world.worker(fake):
        data = await world.generate()
        await confirm_and_continue(world.owner, data["task_id"])
        task = await world.task(data["task_id"])

    assert task["status"] == "succeeded", task["error"]
    stages = _stages(task)
    assert stages["architecture"] == "succeeded"
    assert [stages[key] for key in CODE_STAGES] == ["skipped"] * 5
    assert task["result"]["code_stages"] == "skipped"
