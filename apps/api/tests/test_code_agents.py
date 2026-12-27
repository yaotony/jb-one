"""程式碼階段（P4-e #53）：A05／A06／A07、Agent 工具、自動修正迴圈、PR 意見。

連真的 PostgreSQL／Redis；三個假實作全部用介面注入：
- 模型：`FakeProvider`（Gateway 照常遮罩、記 `llm_calls`）
- Gitea：`FakeGitClient`（api 用 `app.state.git_client`；worker 與 sandbox-worker 用 git_factory，
  三邊同一個假 repo）
- Sandbox：`FakeSandbox`（依服務名稱或 attempt 回腳本化結果）

Celery eager：`POST /specifications/{id}/confirm` 回應前，worker 就在同一個請求裡跑完程式碼階段
（建置也是 eager，在 sandbox-worker 的程式碼裡同步跑完）。取消測試用背景執行緒跑 worker。
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import GENERAL_USER
from app.models import (
    Agent,
    AgentExecution,
    AgentTask,
    Application,
    CodeService,
    CodeServiceBuild,
    LlmCall,
    TaskEvent,
)
from app.services.llm_calls import SqlCallLogStore
from jb_one_agents.testing import (
    code_turn,
    sample_api_code,
    sample_api_service,
    sample_migration,
)
from jb_one_git.testing import FakeGitClient
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.agents_catalog import AGENTS_BY_CODE
from jb_one_llm.testing import FakeProvider, FakeStep, gateway_test_settings
from jb_one_sandbox import SandboxSettings, ScanFinding
from jb_one_sandbox.testing import FakeSandbox, Script
from jb_one_worker.build_runtime import BuildWorkerSettings, override_build_runtime
from jb_one_worker.celery_app import celery_app
from jb_one_worker.runner import run_task
from jb_one_worker.runtime import override_runtime
from jb_one_worker.settings import WorkerSettings
from jb_one_worker.tasks import run_agent_task
from tests.conftest import ClientFactory
from tests.project_helpers import (
    PROJECTS,
    Actor,
    add_member,
    create_department,
    create_user_in,
    sign_in,
)
from tests.task_helpers import (
    GENERATE,
    TASKS,
    TICKET,
    automation_none_step,
    confirm_and_continue,
    contract_step,
    generation_steps,
    open_sse,
    runtime_ok,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
SPECS = f"{API}/specifications"
SECRET_KEY = "test-secrets-encryption-key-0123456789abcdef"
SERVICE = "workhour_report"
PHONE = "0912345678"
REQUEST = "幫我建工時管理系統，每週自動依規則計算各部門工時並產出可下載的 Excel"
CODE_STAGES = ["database", "backend", "frontend", "build", "deployment"]


@dataclass
class World:
    database_url: str
    redis_url: str
    root: Path
    app: FastAPI
    fake_git: FakeGitClient
    owner: Actor
    member: Actor
    project: dict[str, Any]
    repo: str
    sandbox: FakeSandbox = field(default_factory=FakeSandbox)

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    @contextmanager
    def worker(
        self,
        fake: FakeProvider,
        *,
        token_budget: int = 2_000_000,
        build_timeout: int = 3_600,
        enqueue_build: Callable[[uuid.UUID], None] | None = None,
    ) -> Iterator[None]:
        def gateway_factory(factory: Any, redis: Any) -> AIGateway:
            settings = gateway_test_settings(
                anthropic_api_key="sk-ant-test-not-real",
                ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            )
            return AIGateway(
                settings,
                state=RedisStateStore(redis),
                call_log=SqlCallLogStore(factory),
                providers=[fake],
            )

        worker_settings = WorkerSettings(
            database_url=self.database_url,
            redis_url=self.redis_url,
            attachment_root=str(self.root),
            task_redis_key_prefix=f"jb-one-test:tasks:{uuid.uuid4().hex}",
            secrets_encryption_key=SECRET_KEY,
            gitea_url="http://gitea.fake",
            code_generation_token_budget=token_budget,
            code_build_total_timeout_seconds=build_timeout,
            code_build_poll_seconds=0.05,
            # 這個檔案驗收的是 #53 的程式碼階段：停在「建置通過、待合併」；
            # 合併與部署（P4-f #54）在 test_release_deploy.py
            code_auto_merge_enabled=False,
        )
        build_settings = BuildWorkerSettings(
            database_url=self.database_url,
            redis_url=self.redis_url,
            secrets_encryption_key=SECRET_KEY,
            build_log_root=str(self.root / "build-logs"),
            build_redis_key_prefix=f"jb-one-test:builds:{uuid.uuid4().hex}",
        )
        previous = celery_app.conf.task_always_eager
        celery_app.conf.task_always_eager = True
        try:
            with (
                override_runtime(
                    settings=worker_settings,
                    gateway_factory=gateway_factory,
                    git_factory=lambda token: self.fake_git,
                    enqueue_build=enqueue_build,
                ),
                override_build_runtime(
                    settings=build_settings,
                    sandbox=SandboxSettings(),
                    git_factory=lambda token: self.fake_git,
                    runner_factory=self.sandbox.factory,
                ),
                # Metadata 階段的部署（#86）：假 runtime
                runtime_ok(self.database_url, self.redis_url),
            ):
                yield
        finally:
            celery_app.conf.task_always_eager = previous

    async def generate_and_confirm(self, fake: FakeProvider, **worker: Any) -> dict[str, Any]:
        """需求分析 → 確認文件閘門（#86）→ Metadata 階段 → 服務合約（等確認）→ Owner 確認 →
        程式碼階段（eager 跑完）。"""
        with self.worker(fake, **worker):
            response = await self.member.post(
                GENERATE, {"project_id": self.project_id, "request": REQUEST}
            )
            assert response.status_code == 202, response.text
            data: dict[str, Any] = response.json()["data"]
            assert data["task"]["result"]["waiting_reason"] == "confirm_documents"
            await confirm_and_continue(self.owner, data["task_id"])
            data["task"] = await self.task(data["task_id"])
            assert data["task"]["status"] == "waiting_user", data["task"]
            contract_id = data["task"]["result"]["contract_id"]
            confirmed = await self.owner.post(f"{SPECS}/{contract_id}/confirm", {})
            assert confirmed.status_code == 200, confirmed.text
        return data

    async def task(self, task_id: str) -> dict[str, Any]:
        response = await self.member.get(f"{TASKS}/{task_id}")
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        response = await self.member.get(f"{API}/conversations/{conversation_id}/messages")
        data: list[dict[str, Any]] = response.json()["data"]
        return data

    def branch(self, task_id: str) -> str:
        return f"ai/{task_id}/{SERVICE}"

    def files(self, task_id: str) -> dict[str, str]:
        return self.fake_git.repo(self.repo).branches[self.branch(task_id)].files

    async def builds(self) -> list[Any]:
        return await _scalars(
            self.database_url,
            select(CodeServiceBuild)
            .join(CodeService, CodeService.id == CodeServiceBuild.service_id)
            .join(Application, Application.id == CodeService.application_id)
            .where(
                CodeService.name == SERVICE,
                Application.project_id == uuid.UUID(self.project_id),
            )
            .order_by(CodeServiceBuild.created_at),
        )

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

    async def sse(self, until: str) -> list[str]:
        """從頭補發 Project 事件流（SSE），回傳事件型別（讀到 `until` 為止）。"""
        ticket = await self.owner.post(TICKET, {"project_id": self.project_id})
        assert ticket.status_code == 200, ticket.text
        stream = await open_sse(
            self.app,
            f"{API}/projects/{self.project_id}/events?ticket={ticket.json()['data']['ticket']}"
            "&last_event_id=0",
        )
        try:
            events = await stream.wait_for(lambda evs: any(e.event == until for e in evs), 10)
        finally:
            await stream.close()
        return [e.event for e in events]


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


async def _execute(database_url: str, stmt: Any) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(stmt)
    finally:
        await engine.dispose()


@pytest.fixture
async def world(
    migrated_database: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = migrated_database
    fake_git = FakeGitClient()
    apps: list[FastAPI] = []

    def configure(app: FastAPI) -> None:
        app.state.git_client = fake_git
        apps.append(app)

    async with make_auth_client(
        configure=configure, secrets_encryption_key=SECRET_KEY, attachment_root=str(tmp_path)
    ) as client:
        dept = await create_department(db)
        owner = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        member = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        created = await owner.post(PROJECTS, {"name": "工時管理專案"})
        assert created.status_code == 201, created.text
        project = created.json()["data"]
        assert (await add_member(owner, project["id"], member.account)).status_code == 201
        application = (await owner.get(f"{PROJECTS}/{project['id']}/application")).json()["data"]
        assert application["repo"]["status"] == "ready"
        yield World(
            db,
            redis_url,
            tmp_path,
            apps[0],
            fake_git,
            owner,
            member,
            project,
            application["gitea_repo"],
        )


def _stages(task: dict[str, Any]) -> dict[str, str]:
    return {child["stage"]: child["status"] for child in task["children"]}


def _script(*code_steps: FakeStep, service: dict[str, Any] | None = None) -> FakeProvider:
    return FakeProvider(
        [
            submit_step(),
            summary_step(),
            *generation_steps(),
            automation_none_step(),
            contract_step(service or sample_api_service()),
            *code_steps,
        ]
    )


# ---- 一個 api 服務：migration＋程式碼 → PR → 建置 passed → 待合併 ----


async def test_api_service_flows_to_awaiting_merge(world: World) -> None:
    fake = _script(code_turn(sample_migration(), "建立 weekly_hours"), code_turn(sample_api_code()))
    data = await world.generate_and_confirm(fake)
    task_id, conversation_id = data["task_id"], data["conversation_id"]

    task = await world.task(task_id)
    assert task["status"] == "queued", task["error"]  # 停在「建置通過、待合併」，不算進行中
    assert task["result"]["code_status"] == "awaiting_merge"
    stages = _stages(task)
    assert [stages[k] for k in CODE_STAGES] == ["succeeded"] * 4 + ["queued"]
    [pr_info] = task["result"]["pull_requests"]
    assert pr_info["service"] == SERVICE and pr_info["attempt"] == 1

    # migration 與程式碼都寫在 feature branch（名稱含任務 id）；main 不動
    files = world.files(task_id)
    assert f"{SERVICE}/migrations/versions/0001_weekly_hours.py" in files
    assert f"{SERVICE}/service/routes/contract.py" in files
    assert "jb-one.manifest.json" in files
    main = world.fake_git.repo(world.repo).branches["main"].files
    assert not any(path.startswith(f"{SERVICE}/") for path in main)

    # PR 開啟（描述含合約摘要），沒有合併；Gitea 狀態檢查 success
    [pull] = world.fake_git.repo(world.repo).pulls.values()
    assert pull.number == pr_info["pr_number"] and pull.head == world.branch(task_id)
    assert pull.state == "open" and not pull.merged
    assert "服務合約 v1" in pull.body and "/reports/weekly" in pull.body
    head = world.fake_git.repo(world.repo).branches[world.branch(task_id)].head
    assert world.fake_git.repo(world.repo).statuses[head] == {"jb-one/checks": "success"}

    # 建置：trigger=agent、帶 task_id（後端子任務）與 PR 編號，passed
    backend = next(c for c in task["children"] if c["stage"] == "backend")
    [build] = await world.builds()
    assert (build.trigger, build.status, build.attempt) == ("agent", "passed", 1)
    assert build.task_id == uuid.UUID(backend["id"]) and build.pr_number == pull.number
    assert build.git_commit == head

    # agent_executions.log 有工具呼叫
    logs = (
        await _scalars(
            world.database_url,
            select(AgentExecution.log).where(AgentExecution.task_id == uuid.UUID(backend["id"])),
        )
    )[0]
    tools = [e for e in logs if e["type"] == "tool"]
    assert {"repo.write_files", "repo.open_pr", "sandbox.run_checks", "repo.read_tree"} <= {
        e["tool"] for e in tools
    }
    assert all(e["status"] == "ok" for e in tools)

    # llm_calls.metadata 記 stage 與 service
    metadata = [
        row.call_metadata
        for row in await _scalars(
            world.database_url,
            select(LlmCall).where(LlmCall.project_id == uuid.UUID(world.project_id)),
        )
    ]
    assert {"stage": "backend", "service": SERVICE} in metadata
    assert {"stage": "database", "service": SERVICE} in metadata
    assert {"stage": "requirement"} in metadata

    # SSE：pr.opened、build.completed；對話有待合併的系統訊息
    events = await world.events(task_id)
    opened = [p for t, p in events if t == "pr.opened"]
    assert opened and opened[0]["service"] == SERVICE and opened[0]["pr_number"] == pull.number
    assert any(t == "build.completed" for t, _ in events)
    messages = await world.messages(conversation_id)
    assert "待合併" in messages[-1]["content"] and messages[-1]["role"] == "system"
    assert fake.calls == 10  # 含自動化流程（A08，P6-g2 #72）判斷不需要的一次

    # 待合併不算進行中：同一段對話可以再送需求（舊任務取消，PR 保留）
    with world.worker(
        FakeProvider([submit_step("toolu_2"), summary_step(), contract_step(call_id="c2")])
    ):
        again = await world.member.post(
            GENERATE,
            {
                "project_id": world.project_id,
                "conversation_id": conversation_id,
                "request": "改成 DSL 就好",
            },
        )
    assert again.status_code == 202, again.text
    assert (await world.task(task_id))["status"] == "cancelled"
    assert world.fake_git.repo(world.repo).pulls[pull.number].state == "open"


# ---- 第一次檢查失敗、第二次通過 ----


async def test_first_check_fails_then_fix_passes(world: World) -> None:
    world.sandbox = FakeSandbox(
        scripts={
            (SERVICE, 1): Script(failed_checks={"pytest": f"2 個測試失敗：聯絡人 {PHONE} 格式錯誤"})
        }
    )
    fake = _script(
        code_turn(sample_migration()),
        code_turn(sample_api_code()),
        code_turn(sample_api_code(note="v2"), "修正測試", call_id="fix"),
    )
    data = await world.generate_and_confirm(fake)
    task = await world.task(data["task_id"])
    assert task["result"]["code_status"] == "awaiting_merge"
    assert task["result"]["pull_requests"][0]["attempt"] == 2

    builds = await world.builds()
    assert [(b.attempt, b.status) for b in builds] == [(1, "failed"), (2, "passed")]
    assert builds[0].checks[-1]["name"] == "pytest" or "pytest" in [
        c["name"] for c in builds[0].checks if c["status"] == "failed"
    ]

    # 修正指令含失敗項目且已遮罩：執行日誌與送給模型的內容都沒有原始電話
    backend = next(c for c in task["children"] if c["stage"] == "backend")
    logs = (
        await _scalars(
            world.database_url,
            select(AgentExecution.log).where(AgentExecution.task_id == uuid.UUID(backend["id"])),
        )
    )[0]
    [fix] = [e for e in logs if e["type"] == "fix"]
    assert fix["failed_checks"] == ["pytest"] and fix["round"] == 1
    assert "pytest" in fix["instruction"] and "[手機]" in fix["instruction"]
    assert PHONE not in str(logs)
    fix_prompt = fake.requests[-1].messages[0].content
    assert isinstance(fix_prompt, str) and "pytest" in fix_prompt and PHONE not in fix_prompt
    assert "v2" in world.files(data["task_id"])[f"{SERVICE}/service/routes/contract.py"]


# ---- 資安掃描沒過（P5-c #74）→ 交回 A06 自動修正，第 2 輪通過 ----


async def test_security_scan_failure_goes_back_to_a06_and_round_two_passes(world: World) -> None:
    finding = ScanFinding(
        "semgrep",
        "py-eval-exec",
        "high",
        f"不可使用 eval（聯絡人 {PHONE}）",
        "service/routes/contract.py",
        8,
    )
    world.sandbox = FakeSandbox(
        scripts={(SERVICE, 1): Script(scan_findings={"semgrep": (finding,)})}
    )
    fake = _script(
        code_turn(sample_migration()),
        code_turn(sample_api_code()),
        code_turn(sample_api_code(note="v2"), "移除 eval", call_id="fix"),
    )
    data = await world.generate_and_confirm(fake)
    task = await world.task(data["task_id"])
    assert task["result"]["code_status"] == "awaiting_merge", task.get("error")

    builds = await world.builds()
    assert [(b.attempt, b.status) for b in builds] == [(1, "failed"), (2, "passed")]
    first = {c["name"]: c["status"] for c in builds[0].checks}
    assert first["semgrep"] == "failed" and builds[0].error_code == "CHECKS_FAILED"
    assert {c["name"]: c["status"] for c in builds[1].checks}["semgrep"] == "passed"

    # 修正指令只含工具、規則、檔案:行、嚴重度、說明，並經 Gateway 遮罩（沿用 #53）
    backend = next(c for c in task["children"] if c["stage"] == "backend")
    logs = (
        await _scalars(
            world.database_url,
            select(AgentExecution.log).where(AgentExecution.task_id == uuid.UUID(backend["id"])),
        )
    )[0]
    [fix] = [e for e in logs if e["type"] == "fix"]
    assert fix["failed_checks"] == ["semgrep"]
    assert "[HIGH] semgrep py-eval-exec service/routes/contract.py:8" in fix["instruction"]
    assert "[手機]" in fix["instruction"] and PHONE not in str(logs)
    fix_prompt = fake.requests[-1].messages[0].content
    assert isinstance(fix_prompt, str) and "py-eval-exec" in fix_prompt and PHONE not in fix_prompt


# ---- 連續失敗超過輪數 → failed、PR 保留、build.failed、需要人處理 ----


async def test_checks_keep_failing_beyond_rounds_fails_task(world: World) -> None:
    default = AGENTS_BY_CODE["A06"].max_retries
    await _execute(
        world.database_url, update(Agent).where(Agent.code == "A06").values(max_retries=1)
    )
    world.sandbox = FakeSandbox(
        scripts={SERVICE: Script(failed_checks={"mypy": "service/main.py:3 型別錯誤"})}
    )
    try:
        fake = _script(
            code_turn(sample_migration()),
            code_turn(sample_api_code()),
            code_turn(sample_api_code(note="v2"), call_id="fix1"),
            code_turn(sample_api_code(note="v3"), call_id="never"),
        )
        data = await world.generate_and_confirm(fake)
    finally:
        await _execute(
            world.database_url, update(Agent).where(Agent.code == "A06").values(max_retries=default)
        )
    task = await world.task(data["task_id"])
    assert task["status"] == "failed"
    assert (
        task["error"]["stage"] == "backend" and task["error"]["detail_code"] == "CODE_CHECKS_FAILED"
    )
    stages = _stages(task)
    assert stages["backend"] == "failed" and stages["frontend"] == "queued"
    assert [(b.attempt, b.status) for b in await world.builds()] == [(1, "failed"), (2, "failed")]
    assert fake.calls == 11  # 第 1 次＋修正 1 輪；沒有第 2 輪（含自動化流程的一次）

    [pull] = world.fake_git.repo(world.repo).pulls.values()
    assert pull.state == "open" and not pull.merged  # PR 保留、不合併
    messages = await world.messages(data["conversation_id"])
    warning = next(m for m in messages if "需要人處理" in m["content"])
    assert warning["agent_code"] == "A06" and "mypy" in warning["content"]
    assert "build.failed" in await world.sse("build.failed")


# ---- PR 留意見 → 新一輪與新 commit ----


async def test_owner_pr_comment_runs_new_round_with_new_commit(world: World) -> None:
    fake = _script(
        code_turn(sample_migration()),
        code_turn(sample_api_code()),
        code_turn(sample_api_code(note="依意見"), "Excel 欄位改中文", call_id="rev"),
    )
    data = await world.generate_and_confirm(fake)
    task_id = data["task_id"]
    application = await world.owner.get(f"{PROJECTS}/{world.project_id}/application")
    application_id = application.json()["data"]["id"]
    listed = await world.owner.get(f"{API}/applications/{application_id}/services")
    services = listed.json()["data"]
    [service] = services
    pull_number = world.fake_git.repo(world.repo).pulls[1].number
    head_before = world.fake_git.repo(world.repo).branches[world.branch(task_id)].head
    url = f"{API}/services/{service['id']}/pull-requests/{pull_number}/comments"

    # 一般成員不能留意見；不是 AI 開的 PR 404
    assert (await world.member.post(url, {"body": "改一下"})).status_code == 403
    missing = await world.owner.post(
        f"{API}/services/{service['id']}/pull-requests/99/comments", {"body": "x"}
    )
    assert missing.status_code == 404

    with world.worker(fake):
        response = await world.owner.post(url, {"body": f"Excel 欄位改成中文；有問題打 {PHONE}"})
    assert response.status_code == 202, response.text
    body = response.json()["data"]
    assert body["task_id"] == task_id and body["stage"] == "backend"

    # Gitea 的 PR 有留言；分支多了一個 commit；建置第 2 次通過；任務回到待合併
    pull = world.fake_git.repo(world.repo).pulls[pull_number]
    assert any("Excel 欄位改成中文" in c for c in pull.comments)
    head_after = world.fake_git.repo(world.repo).branches[world.branch(task_id)].head
    assert head_after != head_before
    assert "依意見" in world.files(task_id)[f"{SERVICE}/service/routes/contract.py"]
    assert [(b.attempt, b.status) for b in await world.builds()] == [(1, "passed"), (2, "passed")]
    task = await world.task(task_id)
    assert task["status"] == "queued" and task["result"]["code_status"] == "awaiting_merge"
    prompt = fake.requests[-1].messages[0].content
    assert isinstance(prompt, str) and "Excel 欄位改成中文" in prompt and PHONE not in prompt
    assert len(world.fake_git.repo(world.repo).pulls) == 1

    # 任務在跑的時候不能留意見（這裡用待合併以外的狀態：手動改成 running）
    await _execute(
        world.database_url,
        update(AgentTask).where(AgentTask.id == uuid.UUID(task_id)).values(status="running"),
    )
    busy = await world.owner.post(url, {"body": "再改"})
    assert busy.status_code == 409


# ---- Token 總預算、建置總時限 ----


async def test_code_token_budget_exhausted_fails_task(world: World) -> None:
    fake = _script(code_turn(sample_migration()), code_turn(sample_api_code()))
    data = await world.generate_and_confirm(fake, token_budget=1_000)
    task = await world.task(data["task_id"])
    assert task["status"] == "failed"
    assert task["error"]["code"] == "budget_exceeded" and task["error"]["stage"] == "database"
    assert fake.calls == 9  # 用完總預算後不再呼叫（含自動化流程的一次）
    assert world.sandbox.calls == []


async def test_build_total_timeout_fails_task_and_keeps_pr(world: World) -> None:
    fake = _script(code_turn(sample_migration()), code_turn(sample_api_code()))
    queued: list[uuid.UUID] = []
    data = await world.generate_and_confirm(fake, build_timeout=1, enqueue_build=queued.append)
    task = await world.task(data["task_id"])
    assert task["status"] == "failed"
    assert (
        task["error"]["stage"] == "backend" and task["error"]["detail_code"] == "CODE_BUILD_TIMEOUT"
    )
    assert len(queued) == 1
    assert world.fake_git.repo(world.repo).pulls[1].state == "open"


# ---- 取消 → 不再呼叫 runner 與 Provider ----


@dataclass
class BackgroundWorker:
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


async def test_cancel_during_code_stage_stops_runner_and_provider(world: World) -> None:
    slow = FakeStep.reply("我先看一下 repo", delay_seconds=1.5)
    fake = _script(slow, code_turn(sample_migration()), code_turn(sample_api_code()))
    with world.worker(fake):
        response = await world.member.post(
            GENERATE, {"project_id": world.project_id, "request": REQUEST}
        )
        data = response.json()["data"]
        background = BackgroundWorker()
        world.app.state.enqueue_agent_task = background
        # 確認文件並 continue（#86）：背景執行 Metadata 階段與架構設計，停在等合約確認
        await confirm_and_continue(world.owner, data["task_id"])
        await background.join()
        contract_id = (await world.task(data["task_id"]))["result"]["contract_id"]
        assert (await world.owner.post(f"{SPECS}/{contract_id}/confirm", {})).status_code == 200
        await _until(lambda: fake.calls == 9)
        cancelled = await world.member.post(f"{TASKS}/{data['task_id']}/cancel", {})
        assert cancelled.status_code == 202, cancelled.text
        await background.join()
    task = await world.task(data["task_id"])
    assert task["status"] == "cancelled"
    assert {s for k, s in _stages(task).items() if k in CODE_STAGES} == {"cancelled"}
    assert fake.calls == 9
    assert world.sandbox.calls == []
    assert world.fake_git.repo(world.repo).pulls == {}


# ---- A05／A06／A07 可啟用；停用時程式碼階段不執行 ----


async def test_code_agents_are_implemented_and_disabled_agent_blocks_only_its_work(
    world: World,
) -> None:
    rows = await _scalars(
        world.database_url, select(Agent).where(Agent.code.in_(["A05", "A06", "A07"]))
    )
    assert {(r.code, r.implemented, r.status, r.max_retries) for r in rows} == {
        ("A05", True, "enabled", 3),
        ("A06", True, "enabled", 3),
        ("A07", True, "enabled", 3),
    }
    # 停用用不到的 A07（合約只有 api 服務）：任務照常到待合併
    await _execute(
        world.database_url, update(Agent).where(Agent.code == "A07").values(status="disabled")
    )
    try:
        fake = _script(code_turn(sample_migration()), code_turn(sample_api_code()))
        data = await world.generate_and_confirm(fake)
    finally:
        await _execute(
            world.database_url, update(Agent).where(Agent.code == "A07").values(status="enabled")
        )
    task = await world.task(data["task_id"])
    assert task["status"] == "queued" and task["result"]["code_status"] == "awaiting_merge"

    # 停用要處理資料表的 A05：資料庫設計階段失敗，不呼叫模型（服務這時已是既有服務）。
    # A05 也負責資料模型階段，送出需求與 continue 時 A05 必須啟用（否則 409），
    # 所以先 continue（佇列換成空操作）、再停用 A05，之後由 worker 接手
    try:
        fake = _script(service=sample_api_service(change="existing"))
        with world.worker(fake):
            response = await world.member.post(
                GENERATE, {"project_id": world.project_id, "request": REQUEST}
            )
            assert response.status_code == 202, response.text
            second = response.json()["data"]
            world.app.state.enqueue_agent_task = lambda task_id: None
            await confirm_and_continue(world.owner, second["task_id"])
            await _execute(
                world.database_url,
                update(Agent).where(Agent.code == "A05").values(status="disabled"),
            )
            await run_task(uuid.UUID(second["task_id"]))
            del world.app.state.enqueue_agent_task
            second["task"] = await world.task(second["task_id"])
            contract_id = second["task"]["result"]["contract_id"]
            assert (await world.owner.post(f"{SPECS}/{contract_id}/confirm", {})).status_code == 200
    finally:
        await _execute(
            world.database_url, update(Agent).where(Agent.code == "A05").values(status="enabled")
        )
    task = await world.task(second["task_id"])
    assert task["status"] == "failed" and task["error"]["detail_code"] == "AI_AGENT_DISABLED"
    assert task["error"]["stage"] == "database" and fake.calls == 8
