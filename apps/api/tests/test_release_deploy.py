"""合併、正式 image、app_versions 鎖 digest、測試環境部署與回復、版本比較（P4-f #54）。

連真的 PostgreSQL／Redis，runtime 用 `httpx.ASGITransport`（同 test_deploy_worker）；
假實作全部用介面注入：
- 模型：`FakeProvider`；Gitea：`FakeGitClient`（api、worker 的 Agent token 與管理 token、
  sandbox-worker 三邊同一個假 repo）；Sandbox：`FakeSandbox`（build／push 腳本化）；
- 服務 container：`FakeContainerRuntime`（記錄每個 `ContainerSpec`，健康檢查可腳本化失敗）。

Celery eager：`POST /specifications/{id}/confirm` 回應前，worker 就在同一個請求裡跑完程式碼階段與
部署階段（建置、啟動 container 也是 eager／程序內執行）。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import GENERAL_USER, IT_ADMIN
from app.models import (
    AgentTask,
    Application,
    AppSecret,
    AppVersion,
    AuditLog,
    CodeServiceBuild,
    Deployment,
    EventOutbox,
    SecurityFinding,
    TaskEvent,
)
from app.services.llm_calls import SqlCallLogStore
from jb_one_agents.testing import code_turn, sample_api_code, sample_api_service, sample_migration
from jb_one_codegen.keys import derive_app_signing_key
from jb_one_git.testing import FakeGitClient
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.testing import FakeProvider, gateway_test_settings
from jb_one_sandbox import SandboxSettings, ScanFinding
from jb_one_sandbox.testing import FakeContainerRuntime, FakeSandbox, Script
from jb_one_worker._async import run_sync
from jb_one_worker.build_runtime import BuildWorkerSettings, override_build_runtime
from jb_one_worker.celery_app import celery_app
from jb_one_worker.deploy_runtime import DeployWorkerSettings, override_deploy_runtime
from jb_one_worker.runtime import override_runtime
from jb_one_worker.service_deploys import (
    ServiceDeploySettings,
    override_service_deploys,
    run_service_cleanup,
    run_service_deploy,
)
from jb_one_worker.settings import WorkerSettings
from jb_one_worker.tasks import run_agent_task
from tests.application_helpers import generated_dsl_for, make_version
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory
from tests.project_helpers import (
    PROJECTS,
    Actor,
    add_member,
    create_department,
    create_user_in,
    sign_in,
)
from tests.runtime_helpers import TEST_INTERNAL_SECRET, RuntimeDb, runtime_client, runtime_db
from tests.task_helpers import (
    GENERATE,
    TASKS,
    automation_none_step,
    confirm_and_continue,
    contract_step,
    generation_steps,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

API = "/api/v1"
SPECS = f"{API}/specifications"
SECRET_KEY = "test-secrets-encryption-key-0123456789abcdef"
SIGNING_SECRET = "test-service-signing-secret-0123456789abcdef"
DB_TEMPLATE = "postgresql://{role}:svc-pw-not-real@postgres:5432/jb_one?app={code}"
NETWORK = "jb-one-code-services-test"
SERVICE = "workhour_report"
HR_KEY = "hr-api-key-THIS-MUST-NEVER-LEAK-9f3a"
REQUEST = "幫我建工時管理系統，每週自動依規則計算各部門工時並產出可下載的 Excel"


@dataclass
class World:
    db: RuntimeDb
    redis_url: str
    root: Path
    app: FastAPI
    fake_git: FakeGitClient
    owner: Actor
    member: Actor
    it_admin: Actor
    project: dict[str, Any]
    application: dict[str, Any]
    sandbox: FakeSandbox = field(default_factory=FakeSandbox)
    containers: FakeContainerRuntime = field(default_factory=FakeContainerRuntime)

    @property
    def url(self) -> str:
        return self.db.database_url

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    @property
    def application_id(self) -> uuid.UUID:
        return uuid.UUID(self.application["id"])

    @property
    def code(self) -> str:
        return str(self.application["code"])

    @property
    def repo(self) -> str:
        return str(self.application["gitea_repo"])

    @contextmanager
    def worker(
        self, fake: FakeProvider | None = None, *, auto_merge: bool = True
    ) -> Iterator[None]:
        provider = fake or FakeProvider([])

        def gateway_factory(factory: Any, redis: Any) -> AIGateway:
            settings = gateway_test_settings(
                anthropic_api_key="sk-ant-test-not-real",
                ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            )
            return AIGateway(
                settings,
                state=RedisStateStore(redis),
                call_log=SqlCallLogStore(factory),
                providers=[provider],
            )

        worker_settings = WorkerSettings(
            database_url=self.url,
            redis_url=self.redis_url,
            attachment_root=str(self.root),
            task_redis_key_prefix=f"jb-one-test:tasks:{uuid.uuid4().hex}",
            secrets_encryption_key=SECRET_KEY,
            gitea_url="http://gitea.fake",
            gitea_admin_token="fake-admin-token-0123456789",
            code_build_poll_seconds=0.05,
            code_auto_merge_enabled=auto_merge,
        )
        build_settings = BuildWorkerSettings(
            database_url=self.url,
            redis_url=self.redis_url,
            secrets_encryption_key=SECRET_KEY,
            build_log_root=str(self.root / "build-logs"),
            build_redis_key_prefix=f"jb-one-test:builds:{uuid.uuid4().hex}",
            code_service_registry="registry.test:5000",
        )
        deploy_settings = DeployWorkerSettings(
            database_url=self.url,
            redis_url=self.redis_url,
            runtime_internal_secret=SecretStr(TEST_INTERNAL_SECRET),
            secrets_encryption_key=SecretStr(SECRET_KEY),
            service_signing_secret=SecretStr(SIGNING_SECRET),
            code_service_database_url_template=SecretStr(DB_TEMPLATE),
            code_service_deploy_poll_seconds=0.05,
        )
        service_settings = ServiceDeploySettings(
            redis_url=self.redis_url,
            secrets_encryption_key=SecretStr(SECRET_KEY),
            code_service_network=NETWORK,
            code_service_health_timeout_seconds=1,
            code_service_registry="registry.test:5000",
        )
        previous = celery_app.conf.task_always_eager
        celery_app.conf.task_always_eager = True
        try:
            with (
                override_runtime(
                    settings=worker_settings,
                    gateway_factory=gateway_factory,
                    git_factory=lambda token: self.fake_git,
                    admin_git_factory=lambda: self.fake_git,
                ),
                override_build_runtime(
                    settings=build_settings,
                    sandbox=SandboxSettings(),
                    git_factory=lambda token: self.fake_git,
                    runner_factory=self.sandbox.factory,
                ),
                override_deploy_runtime(
                    settings=deploy_settings,
                    client_factory=lambda: runtime_client(self.db, self.redis_url),
                    # sandbox 佇列的「啟動服務 container」：測試在程序內直接執行
                    dispatch_service_deploy=_run_service_deploy_inline,
                    dispatch_service_cleanup=_run_service_cleanup_inline,
                ),
                override_service_deploys(
                    settings=service_settings, container_factory=self.containers.factory
                ),
            ):
                yield
        finally:
            celery_app.conf.task_always_eager = previous

    async def deploy_dsl_version(self) -> uuid.UUID:
        """先有一個只有 DSL 的測試版本 v1（runtime 建好 schema），之後的回復目標。"""
        version_id = await make_version(
            self.url, self.application, dsl=generated_dsl_for(self.code)
        )
        with self.worker():
            response = await self.owner.post(
                f"{API}/applications/{self.application_id}/deployments",
                {"app_version_id": str(version_id)},
            )
        assert response.status_code == 202, response.text
        assert response.json()["data"]["status"] == "succeeded", response.text
        return version_id

    async def set_secret(self, value: str = HR_KEY) -> dict[str, Any]:
        with self.worker():
            response = await self.it_admin.put(
                f"{API}/applications/{self.application_id}/secrets",
                {"secrets": {"HR_API_KEY": value}},
            )
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def generate_and_confirm(self, *, auto_merge: bool = True) -> str:
        """需求分析 → 確認文件、continue → Metadata 階段（#86，產出與 v1 相同的 DSL）→ 服務合約
        → Owner 確認 → 程式碼階段 → 部署階段（eager 一路跑完）。"""
        fake = FakeProvider(
            [
                submit_step(),
                summary_step(),
                *generation_steps(self.code),
                # 需求句有「每週」：自動化流程（A08，P6-g2 #72）呼叫一次模型、判斷不需要
                automation_none_step(),
                contract_step(sample_api_service()),
                code_turn(sample_migration(), "建立 weekly_hours"),
                code_turn(sample_api_code()),
            ]
        )
        with self.worker(fake, auto_merge=auto_merge):
            response = await self.member.post(
                GENERATE, {"project_id": self.project_id, "request": REQUEST}
            )
            assert response.status_code == 202, response.text
            data = response.json()["data"]
            # 確認文件閘門（#86）：Metadata 階段（與 v1 相同的 DSL）部署完才進服務合約
            await confirm_and_continue(self.owner, str(data["task_id"]))
            task = await self.task(str(data["task_id"]))
            contract_id = task["result"]["contract_id"]
            confirmed = await self.owner.post(f"{SPECS}/{contract_id}/confirm", {})
            assert confirmed.status_code == 200, confirmed.text
        assert fake.calls == 10
        return str(data["task_id"])

    async def task(self, task_id: str) -> dict[str, Any]:
        response = await self.member.get(f"{TASKS}/{task_id}")
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def events(self, task_id: str) -> list[tuple[str, dict[str, Any]]]:
        tree = select(AgentTask.id).where(
            (AgentTask.id == uuid.UUID(task_id)) | (AgentTask.parent_task_id == uuid.UUID(task_id))
        )
        rows = await _rows(
            self.url,
            select(TaskEvent.event_type, TaskEvent.payload)
            .where(TaskEvent.task_id.in_(tree))
            .order_by(TaskEvent.id),
        )
        return [(row.event_type, row.payload) for row in rows]

    async def project_events(self, *types: str) -> list[tuple[str, dict[str, Any]]]:
        rows = await _rows(
            self.url,
            select(TaskEvent.event_type, TaskEvent.payload)
            .where(
                TaskEvent.project_id == uuid.UUID(self.project_id),
                TaskEvent.event_type.in_(types),
            )
            .order_by(TaskEvent.id),
        )
        return [(row.event_type, row.payload) for row in rows]

    async def load(self) -> tuple[Application, list[AppVersion], list[Deployment]]:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                application = await session.get(Application, self.application_id)
                assert application is not None
                versions = list(
                    (
                        await session.scalars(
                            select(AppVersion)
                            .where(AppVersion.application_id == self.application_id)
                            .order_by(AppVersion.version)
                        )
                    ).all()
                )
                deployments = list(
                    (
                        await session.scalars(
                            select(Deployment)
                            .where(Deployment.application_id == self.application_id)
                            .order_by(Deployment.created_at)
                        )
                    ).all()
                )
                return application, versions, deployments
        finally:
            await engine.dispose()


def _run_service_deploy_inline(job: dict[str, Any]) -> None:
    run_sync(run_service_deploy(job))


def _run_service_cleanup_inline(job: dict[str, Any]) -> None:
    run_sync(run_service_cleanup(job))


async def _rows(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(stmt)).all())
    finally:
        await engine.dispose()


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = runtime_db.database_url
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
        it_admin = await sign_in(client, await create_user_in(db, dept, IT_ADMIN))
        created = await owner.post(PROJECTS, {"name": "工時管理專案"})
        assert created.status_code == 201, created.text
        project = created.json()["data"]
        assert (await add_member(owner, project["id"], member.account)).status_code == 201
        application = (await owner.get(f"{PROJECTS}/{project['id']}/application")).json()["data"]
        assert application["repo"]["status"] == "ready"
        yield World(
            runtime_db,
            redis_url,
            tmp_path,
            apps[0],
            fake_git,
            owner,
            member,
            it_admin,
            project,
            application,
        )


def _stages(task: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {child["stage"]: child for child in task["children"]}


# ---- 待合併 → PR merged → 正式 image → 新版本 → 測試環境 → deploy.completed ----


async def test_merge_release_and_deploy_to_test_environment(world: World) -> None:
    v1 = await world.deploy_dsl_version()
    await world.set_secret()
    task_id = await world.generate_and_confirm()

    task = await world.task(task_id)
    assert task["status"] == "succeeded", task["error"]
    assert task["result"]["code_status"] == "deployed"
    deployment_stage = _stages(task)["deployment"]
    assert deployment_stage["status"] == "succeeded"

    # PR 合併到 main（管理 token、平台閘門後 force）；main 有服務程式碼
    repo = world.fake_git.repo(world.repo)
    [pull] = repo.pulls.values()
    assert pull.merged and pull.state == "closed"
    assert world.fake_git.merges == [(world.repo, pull.number, True)]
    main = repo.branches["main"]
    assert f"{SERVICE}/service/routes/contract.py" in main.files

    # 正式 image：trigger=merge 的建置（branch main、main commit），push 之前先跑 trivy_image
    # （P5-c #74），通過才推到內部 registry
    assert f"push:{SERVICE}" in world.sandbox.calls
    assert world.sandbox.scans[-1] == (SERVICE, ("trivy_image",))
    calls = world.sandbox.calls
    assert calls.index(f"scan:{SERVICE}", calls.index(f"run_checks:{SERVICE}") + 1) < calls.index(
        f"push:{SERVICE}"
    )
    [reference] = world.sandbox.pushed
    assert reference.startswith(f"registry.test:5000/jb-one-apps/{world.code}/{SERVICE}@sha256:")

    # v2 是 Metadata 階段（#86）產生的版本（DSL 與 v1 相同，只改 DSL、沒有服務）；
    # 新版本 v3：DSL 沿用測試版本、services 鎖 digest、git_commit_hash＝main、validated → deployed
    application, versions, deployments = await world.load()
    assert [v.version for v in versions] == [1, 2, 3]
    old, metadata, new = versions
    assert metadata.dsl == old.dsl and metadata.services == {}
    assert new.dsl == old.dsl and new.dsl_version == old.dsl_version
    assert new.git_commit_hash == main.head
    assert new.source_task_id == uuid.UUID(task_id)
    entry = new.services[SERVICE]
    assert entry["image"] == reference
    assert entry["image_digest"] == reference.rpartition("@")[2]
    assert (entry["port"], entry["health_path"]) == (8000, "/healthz")
    assert entry["required_secrets"] == ["HR_API_KEY"]
    assert new.status == "deployed" and old.status == "superseded"
    # 掃描狀態：沒有程式碼服務的版本 not_applicable；合併建置的 trivy_image 通過 → passed
    assert (old.scan_status, metadata.scan_status, new.scan_status) == (
        "not_applicable",
        "not_applicable",
        "passed",
    )

    # 測試環境指向新版
    assert application.test_version_id == new.id and old.id == v1
    deployment = deployments[-1]
    assert deployment.status == "succeeded" and deployment.app_version_id == new.id

    # plan.services：代理（#49）讀得到的位址與狀態
    [spec] = world.containers.started
    services_plan = deployment.plan["services"]
    assert services_plan[SERVICE]["base_url"] == f"http://{spec.name}:8000"
    assert services_plan[SERVICE]["status"] == "healthy"
    assert services_plan[SERVICE]["image_digest"] == entry["image_digest"]

    # SSE：pr.merged、deploy.completed（都掛在部署子任務）
    events = await world.events(task_id)
    merged = [p for t, p in events if t == "pr.merged"]
    assert merged and merged[0]["service"] == SERVICE and merged[0]["pr_number"] == pull.number
    completed = [p for t, p in events if t == "deploy.completed"]
    assert completed and completed[0]["version"] == 3  # v2 是 Metadata 階段的版本
    assert [t for t, _ in events if t == "deploy.completed"] == ["deploy.completed"]

    # 稽核：合併、部署
    merged_audit = [
        row
        for row in await audit_rows(world.url, action="application.pr_merged")
        if row.resource_id == str(world.application_id)
    ]
    assert merged_audit and merged_audit[0].details["pr_number"] == pull.number
    deployed = [
        row
        for row in await audit_rows(world.url, action="application.deployed")
        if row.resource_id == str(world.application_id)
    ]
    # v1、Metadata 階段（#86）的 v2、程式碼服務的 v3 各部署一次
    assert [row.details["result"] for row in deployed] == ["succeeded"] * 3


async def test_service_container_isolation_parameters(world: World) -> None:
    await world.deploy_dsl_version()
    await world.set_secret()
    await world.generate_and_confirm()

    [spec] = world.containers.started
    # 非 root、唯讀根檔案系統、只有 /tmp 是 tmpfs
    assert spec.user == "10001:10001"
    assert spec.read_only is True
    assert set(spec.tmpfs) == {"/tmp"} and "noexec" in spec.tmpfs["/tmp"]  # noqa: S108
    # 只開 manifest 的 port（Docker 實作實際交給 docker SDK 的參數在
    # apps/runtime/sandbox/tests/test_service_containers.py 斷言：不發布到主機）
    assert spec.exposed_ports == (8000,)
    # 網路只接設定的服務網路；權限最小化與資源上限
    assert spec.network == NETWORK
    assert spec.cap_drop == ("ALL",)
    assert "no-new-privileges:true" in spec.security_opt
    assert spec.memory_bytes > 0 and spec.pids_limit > 0
    # 環境變數：應用專屬的衍生簽章金鑰（不是主金鑰）、DB 角色連線字串、只有這個服務要的憑證
    env = dict(spec.environment)
    assert env["JB_ONE_SIGNING_KEY"] == derive_app_signing_key(SIGNING_SECRET, world.code)
    assert SIGNING_SECRET not in env.values()
    assert env["DATABASE_URL"] == DB_TEMPLATE.format(role=f"app_{world.code}_test", code=world.code)
    assert env["APP_DB_SCHEMA"] == f"app_{world.code}_test"
    assert env["JB_ONE_APP_CODE"] == world.code and env["JB_ONE_SERVICE_NAME"] == SERVICE
    assert env["PORT"] == "8000"
    assert env["HR_API_KEY"] == HR_KEY
    # repr 不含環境變數（秘密不會因為印出 spec 而外流）
    assert HR_KEY not in repr(spec) and "JB_ONE_SIGNING_KEY" not in repr(spec)


async def test_auto_merge_switch_holds_then_adopts_pr_already_merged(world: World) -> None:
    """自動合併停用時停在待合併；有人先在 Gitea 合併了同一個 commit，之後接手時直接採用（冪等）。"""
    await world.deploy_dsl_version()
    await world.set_secret()
    task_id = await world.generate_and_confirm(auto_merge=False)
    task = await world.task(task_id)
    assert task["status"] == "queued" and task["result"]["code_status"] == "awaiting_merge"
    assert world.fake_git.merges == []

    [pull] = world.fake_git.repo(world.repo).pulls.values()
    await world.fake_git.merge_pr(world.repo, pull.number, force=True)  # 有人先手動合併
    with world.worker():
        assert run_agent_task(task_id) == "succeeded"

    task = await world.task(task_id)
    assert task["result"]["code_status"] == "deployed"
    assert len(world.fake_git.merges) == 1  # 平台沒有再合併一次
    application, versions, _ = await world.load()
    assert application.test_version_id == versions[-1].id
    assert versions[-1].git_commit_hash == world.fake_git.repo(world.repo).branches["main"].head


# ---- 健康檢查失敗 → 自動退回上一版 ----


async def test_health_check_failure_rolls_back_to_previous_version(world: World) -> None:
    v1 = await world.deploy_dsl_version()
    await world.set_secret()
    world.containers.unhealthy[SERVICE] = "HTTP 500"
    task_id = await world.generate_and_confirm()

    # 任務 failed，原因是人話（含版本、失敗原因、已退回哪一版）。
    # v2 是 Metadata 階段（#86）部署的版本，程式碼服務的新版本是 v3，失敗後退回 v2
    task = await world.task(task_id)
    assert task["status"] == "failed"
    message = task["error"]["message"]
    assert "v3" in message and "健康檢查" in message and "已自動退回 v2" in message
    assert _stages(task)["deployment"]["status"] == "failed"

    # 測試環境指標仍是部署前的版本（v2）；失敗的部署 + 一筆 rollback_from＝v3 的回復部署
    application, versions, deployments = await world.load()
    assert versions[0].id == v1
    previous = versions[1].id
    assert application.test_version_id == previous
    v2 = versions[-1]
    failed, rollback = deployments[-2], deployments[-1]
    assert failed.app_version_id == v2.id and failed.status == "failed"
    assert failed.log[-1]["event"] == "step_failed:services"
    assert failed.log[-1]["error_code"] == "SERVICE_HEALTH_CHECK_FAILED"
    assert failed.plan["services"][SERVICE]["status"] == "unhealthy"
    assert rollback.app_version_id == previous and rollback.rollback_from == v2.id
    assert rollback.status == "succeeded"
    assert v2.status == "validated"  # 沒有被標成 deployed

    # 新版的 container 被移除（舊版 v1 沒有服務，不受影響）
    [spec] = world.containers.started
    assert spec.name in world.containers.removed and not world.containers.containers

    # SSE deploy.rolled_back（沒有 deploy.completed）
    events = await world.events(task_id)
    rolled = [p for t, p in events if t == "deploy.rolled_back"]
    assert len(rolled) == 1
    assert (rolled[0]["from_version"], rolled[0]["to_version"]) == (3, 2)
    assert rolled[0]["deployment_id"] == str(rollback.id)
    assert rolled[0]["result"] == "succeeded"
    assert not [t for t, _ in events if t == "deploy.completed"]

    audit = [
        row
        for row in await audit_rows(world.url, action="application.rolled_back")
        if row.resource_id == str(world.application_id)
    ]
    assert audit and audit[0].details["automatic"] is True


# ---- 手動回復 ----


async def test_manual_rollback_restarts_previous_services_and_requires_manage(
    world: World,
) -> None:
    v1 = await world.deploy_dsl_version()
    await world.set_secret()
    await world.generate_and_confirm()
    _, versions, _ = await world.load()
    v2 = versions[-1].id
    [first] = world.containers.started
    rollback_url = f"{API}/applications/{world.application_id}/environments/test/rollback"

    # 非 manage（專案一般成員）403；不屬於這個應用的版本 422；已是目前版本 409
    denied = await world.member.post(rollback_url, {"app_version_id": str(v1)})
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"
    unknown = await world.owner.post(rollback_url, {"app_version_id": str(uuid.uuid4())})
    assert unknown.status_code == 422
    current = await world.owner.post(rollback_url, {"app_version_id": str(v2)})
    assert current.status_code == 409

    # 切回 v1（沒有服務）：v2 的 container 停掉、測試環境指向 v1
    with world.worker():
        response = await world.owner.post(rollback_url, {"app_version_id": str(v1)})
    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "succeeded" and data["rollback_from"] == str(v2)
    application, _, _ = await world.load()
    assert application.test_version_id == v1
    assert first.name in world.containers.removed and not world.containers.containers

    # 再切回 v2：重新啟動 v2 的服務（同一份 image 與環境變數 → 同一個 container 名稱）
    with world.worker():
        again = await world.owner.post(rollback_url, {"app_version_id": str(v2)})
    assert again.status_code == 202, again.text
    assert again.json()["data"]["status"] == "succeeded"
    application, _, deployments = await world.load()
    assert application.test_version_id == v2
    assert len(world.containers.started) == 2
    assert world.containers.started[-1].name == first.name
    assert deployments[-1].plan["services"][SERVICE]["status"] == "healthy"

    requested = [
        row
        for row in await audit_rows(world.url, action="application.rollback_requested")
        if row.resource_id == str(world.application_id)
    ]
    assert len(requested) == 2 and requested[0].details["automatic"] is False


# ---- 缺憑證 → 等待憑證 → IT Admin 填入 → 重試成功；憑證不外流 ----


async def test_missing_secret_waits_then_it_admin_fills_and_deploys(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    await world.deploy_dsl_version()
    task_id = await world.generate_and_confirm()

    # 部署停在「等待憑證」，沒有啟動任何 container；任務等待（不是失敗）
    task = await world.task(task_id)
    assert task["status"] == "waiting_user", task["error"]
    stage = _stages(task)["deployment"]
    assert stage["status"] == "waiting_user"
    assert stage["result"]["waiting_reason"] == "secrets"
    assert stage["result"]["missing_secrets"] == ["HR_API_KEY"]
    application, versions, deployments = await world.load()
    waiting = deployments[-1]
    assert waiting.status == "waiting_secrets"
    # 還是程式碼部署前的版本（v2：Metadata 階段（#86）部署的版本）
    assert application.test_version_id == versions[1].id
    assert world.containers.started == []

    # 專案 owner 看得到名稱與是否已設定，但不能改（只有 app_secrets.manage）
    secrets_url = f"{API}/applications/{world.application_id}/secrets"
    listed = await world.owner.get(secrets_url)
    assert listed.status_code == 200
    assert listed.json()["data"]["missing"] == ["HR_API_KEY"]
    assert listed.json()["data"]["can_edit"] is False
    denied = await world.owner.put(secrets_url, {"secrets": {"HR_API_KEY": HR_KEY}})
    assert denied.status_code == 403
    reserved = await world.it_admin.put(secrets_url, {"secrets": {"JB_ONE_SIGNING_KEY": "x"}})
    assert reserved.status_code == 422

    # IT Admin 填入 → 部署重新排入、任務接續 → 成功
    data = await world.set_secret()
    assert data["missing"] == [] and data["items"][0] == {
        **data["items"][0],
        "name": "HR_API_KEY",
        "is_set": True,
        "required_by": [SERVICE],
    }
    task = await world.task(task_id)
    assert task["status"] == "succeeded", task["error"]
    application, versions, deployments = await world.load()
    assert application.test_version_id == versions[-1].id
    resumed = next(d for d in deployments if d.id == waiting.id)
    assert resumed.status == "succeeded"
    assert [e["event"] for e in resumed.log][:3] == ["queued", "waiting_secrets", "secrets_ready"]
    [spec] = world.containers.started
    assert spec.environment["HR_API_KEY"] == HR_KEY

    # 憑證值不在任何 API 回應、部署紀錄、事件、稽核、日誌
    responses = [
        await world.it_admin.get(secrets_url),
        await world.owner.get(f"{API}/deployments/{waiting.id}"),
        await world.owner.get(f"{API}/applications/{world.application_id}/versions"),
        await world.member.get(f"{TASKS}/{task_id}"),
    ]
    for response in responses:
        assert response.status_code == 200
        assert HR_KEY not in response.text
    stored = await _rows(world.url, select(Deployment.plan, Deployment.log))
    assert HR_KEY not in json.dumps([[r.plan, r.log] for r in stored], ensure_ascii=False)
    events = await _rows(world.url, select(TaskEvent.payload))
    assert HR_KEY not in json.dumps([r.payload for r in events], ensure_ascii=False)
    audits = await _rows(world.url, select(AuditLog.details))
    assert HR_KEY not in json.dumps([r.details for r in audits], ensure_ascii=False)
    secret_audit = [
        row
        for row in await audit_rows(world.url, action="application.secrets_updated")
        if row.resource_id == str(world.application_id)
    ]
    assert secret_audit and secret_audit[-1].details["set"] == ["HR_API_KEY"]
    # 資料庫裡存的是密文
    [stored_secret] = await _rows(
        world.url,
        select(AppSecret.value_ciphertext).where(AppSecret.application_id == world.application_id),
    )
    assert stored_secret.value_ciphertext and HR_KEY not in stored_secret.value_ciphertext
    assert HR_KEY not in caplog.text


async def test_new_deployment_supersedes_waiting_one_and_fails_the_waiting_stage(
    world: World,
) -> None:
    v1 = await world.deploy_dsl_version()
    task_id = await world.generate_and_confirm()
    assert (await world.task(task_id))["status"] == "waiting_user"
    _, _, deployments = await world.load()
    waiting = deployments[-1]
    assert waiting.status == "waiting_secrets"

    # 等憑證的期間，owner 又部署了 v1：舊的等待部署被取代，AI 任務不再無限期等待
    with world.worker():
        response = await world.owner.post(
            f"{API}/applications/{world.application_id}/deployments",
            {"app_version_id": str(v1)},
        )
    assert response.status_code == 202, response.text
    _, _, deployments = await world.load()
    superseded = next(d for d in deployments if d.id == waiting.id)
    assert superseded.status == "failed" and superseded.log[-1]["error_code"] == "SUPERSEDED"
    task = await world.task(task_id)
    assert task["status"] == "failed"
    assert task["error"]["detail_code"] == "DEPLOY_SUPERSEDED"
    assert _stages(task)["deployment"]["status"] == "failed"
    # 父任務轉 failed 也要寫 outbox 的 agent_task.failed（#69）
    engine = create_async_engine(world.url)
    try:
        async with AsyncSession(engine) as session:
            failed = list(
                await session.scalars(
                    select(EventOutbox).where(EventOutbox.event_type == "agent_task.failed")
                )
            )
    finally:
        await engine.dispose()
    [event] = [event for event in failed if event.payload["task"]["id"] == task_id]
    assert event.payload["error"]["detail_code"] == "DEPLOY_SUPERSEDED"

    # 之後補憑證也不會把舊版本部署上去
    await world.set_secret()
    application, _, deployments = await world.load()
    assert application.test_version_id == v1
    assert next(d for d in deployments if d.id == waiting.id).status == "failed"


# ---- 版本比較、只改 DSL 不重新 build ----


async def test_compare_versions_and_dsl_only_version_reuses_services(world: World) -> None:
    v1 = await world.deploy_dsl_version()
    await world.set_secret()
    await world.generate_and_confirm()
    _, versions, _ = await world.load()
    v2 = versions[-1]
    compare = f"{API}/applications/{world.application_id}/versions/compare"

    response = await world.member.get(f"{compare}?from={v1}&to={v2.id}")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    # v2 是 Metadata 階段（#86）的版本，程式碼服務的版本是 v3
    assert (data["from_version"]["version"], data["to_version"]["version"]) == (1, 3)
    [service] = data["services"]
    assert service["name"] == SERVICE and service["status"] == "added"
    assert service["to_image_digest"] == v2.services[SERVICE]["image_digest"]
    paths = {f["path"]: f for f in service["files"]}
    contract = paths[f"{SERVICE}/service/routes/contract.py"]
    assert contract["status"] == "added" and "+from fastapi import APIRouter" in contract["diff"]
    assert all(path.startswith(f"{SERVICE}/") for path in paths)
    assert data["dsl_changes"] == []

    # 只改 DSL 的版本：services 與 git_commit_hash 沿用上一版（不重新 build）
    dsl = generated_dsl_for(world.code, name="工時管理系統（改名）")
    v3 = await make_version(world.url, world.application, dsl=dsl)
    _, versions, _ = await world.load()
    third = versions[-1]
    assert third.id == v3
    assert third.services == v2.services and third.git_commit_hash == v2.git_commit_hash
    # image 沒變，掃描狀態也沿用（P5-c #74）
    assert third.scan_status == v2.scan_status == "passed"
    builds_before = len([c for c in world.sandbox.calls if c.startswith("build:")])

    response = await world.member.get(f"{compare}?from={v2.id}&to={v3}")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    [service] = data["services"]
    assert service["status"] == "unchanged" and service["files"] == []
    assert {"path": "$.app.name", "change": "changed"}.items() <= data["dsl_changes"][0].items()
    assert data["dsl_changes"][0]["after"] == "工時管理系統（改名）"

    # 部署只改 DSL 的版本：container 指紋相同，沿用不重建
    with world.worker():
        deployed = await world.owner.post(
            f"{API}/applications/{world.application_id}/deployments",
            {"app_version_id": str(v3)},
        )
    assert deployed.status_code == 202 and deployed.json()["data"]["status"] == "succeeded"
    assert len(world.containers.started) == 1
    _, _, deployments = await world.load()
    assert deployments[-1].plan["services"][SERVICE]["status"] == "reused"
    assert len([c for c in world.sandbox.calls if c.startswith("build:")]) == builds_before

    # 不屬於這個應用的版本 422
    bad = await world.member.get(f"{compare}?from={uuid.uuid4()}&to={v3}")
    assert bad.status_code == 422


# ---- 合併後的正式 image 沒過資安掃描：不推送、部署階段 SECURITY_GATE_BLOCKED（P5-c #74）----


async def test_release_image_scan_failure_blocks_push_and_deployment(world: World) -> None:
    await world.deploy_dsl_version()
    await world.set_secret()
    critical = ScanFinding(
        "trivy_image",
        "CVE-2026-0001",
        "critical",
        "jinja2 sandbox breakout",
        "opt/venv/lib/jinja2",
        package="jinja2",
        installed_version="3.1.4",
        fixed_version="3.1.6",
    )
    # feature branch 的建置通過；合併後重建的正式 image 才有弱點（模板沒有 lockfile）
    world.sandbox = FakeSandbox(default=Script(release_scan_findings={"trivy_image": (critical,)}))
    task_id = await world.generate_and_confirm()

    task = await world.task(task_id)
    assert task["status"] == "failed"
    assert task["error"]["stage"] == "deployment"
    assert task["error"]["detail_code"] == "SECURITY_GATE_BLOCKED"
    assert world.sandbox.pushed == [] and f"push:{SERVICE}" not in world.sandbox.calls
    assert world.containers.started == []

    engine = create_async_engine(world.url)
    try:
        async with AsyncSession(engine) as session:
            [merge] = (
                await session.scalars(
                    select(CodeServiceBuild).where(
                        CodeServiceBuild.trigger == "merge",
                        CodeServiceBuild.task_id == uuid.UUID(_stages(task)["deployment"]["id"]),
                    )
                )
            ).all()
            findings = (
                await session.scalars(
                    select(SecurityFinding).where(SecurityFinding.build_id == merge.id)
                )
            ).all()
    finally:
        await engine.dispose()
    assert merge.status == "failed" and merge.error_code == "SECURITY_GATE_BLOCKED"
    assert [c["name"] for c in merge.checks] == ["build", "trivy_image"]
    assert merge.checks[-1]["status"] == "failed"
    assert [(f.rule_id, f.severity) for f in findings] == [("CVE-2026-0001", "critical")]
    # 沒有產生新版本（只有 DSL 版本與 Metadata 階段的版本）
    _, versions, _ = await world.load()
    assert all(not v.services for v in versions)


# ---- 舊的正式發布端點：410（P5-e2 #77 改用發布申請）----


async def test_publish_endpoint_is_removed(world: World) -> None:
    response = await world.owner.post(f"{API}/applications/{world.application_id}/publish", {})
    assert response.status_code == 410
    error = response.json()["error"]
    assert error["code"] == "PUBLISH_ENDPOINT_REMOVED"
    assert "ADR-0008" in error["message"]
