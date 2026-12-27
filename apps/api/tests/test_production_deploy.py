"""正式部署與回復（P5-e1 #139；ADR-0008、ADR-0020）：`jb_one_worker.production`。

真 PostgreSQL／Redis＋runtime ASGI；程式碼服務 container 用 `FakeContainerRuntime`
（可依 image digest 讓健康檢查失敗）；ops-worker 的 pg_dump 用 `FakeBackupCommands`
（schema 是否存在查真的資料庫）。sandbox 與 ops 佇列的工作都在程序內直接執行。

涵蓋：備份 → 套用 → 服務 → 健康 → 切換；備份失敗不碰 schema；自帶 migration 的服務擋下；
健康檢查失敗自動回復上一版、第一次發布只標失敗；同時只有一筆正式部署；`rollback_production`；
正式環境的憑證與簽章金鑰只進正式 container；缺正式環境憑證時等待、補齊後部署；
沒有任何公開端點能建立正式部署。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.errors import AppError
from app.core.permissions import GENERAL_USER, IT_ADMIN
from app.models import Application, Deployment, TaskEvent
from app.services.app_versions import create_app_version
from jb_one_codegen.keys import derive_app_signing_key
from jb_one_runtime.contracts import AppHealth
from jb_one_sandbox import HealthResult
from jb_one_sandbox.containers import LABEL_DIGEST, LABEL_ENVIRONMENT
from jb_one_sandbox.testing import FakeContainerRuntime
from jb_one_worker._async import run_sync
from jb_one_worker.backups.app_schema import AppBackupSettings, override_app_backups, run_app_backup
from jb_one_worker.backups.testing import FakeBackupCommands
from jb_one_worker.celery_app import celery_app
from jb_one_worker.deploy_runtime import DeployWorkerSettings, override_deploy_runtime
from jb_one_worker.production import (
    ProductionHealthStep,
    deploy_production,
    rollback_production,
    services_with_own_migrations,
)
from jb_one_worker.service_deploys import (
    ServiceDeploySettings,
    override_service_deploys,
    run_service_cleanup,
    run_service_deploy,
)
from tests.application_helpers import dsl_for
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory
from tests.project_helpers import PROJECTS, Actor, create_department, create_user_in, sign_in
from tests.runtime_helpers import (
    TEST_INTERNAL_SECRET,
    RuntimeDb,
    dispose_runtime_app,
    fetch_all,
    make_runtime_app,
    runtime_client,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

API = "/api/v1"
SECRET_KEY = "test-secrets-encryption-key-0123456789abcdef"
SIGNING_SECRET = "test-service-signing-secret-0123456789abcdef"
DB_TEMPLATE = "postgresql://{role}:svc-pw-not-real@postgres:5432/jb_one?app={code}"
NETWORK = "jb-one-code-services-test"
REGISTRY = "registry.test:5000"
SERVICE = "report_api"
TEST_KEY = "hr-key-for-TEST-environment-only"
PROD_KEY = "hr-key-for-PRODUCTION-environment-only"
BACKUP_DIR = "/backups"


class DbBackups(FakeBackupCommands):
    """假的 pg_dump，但 schema 是否存在查真的資料庫（第一次發布時還沒有 schema）。"""

    def __init__(self, database_url: str) -> None:
        super().__init__()
        self._url = database_url.replace("postgresql+asyncpg://", "postgresql://")

    async def schema_exists(self, database_url: str, schema: str) -> bool:
        conn = await asyncpg.connect(self._url)
        try:
            return bool(
                await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname=$1)", schema
                )
            )
        finally:
            await conn.close()


@dataclass
class Containers(FakeContainerRuntime):
    """健康檢查可依 image digest 失敗（同一個服務的新版壞掉、舊版正常）。"""

    bad_digests: set[str] = field(default_factory=set)

    async def check_health(self, url: str, timeout_seconds: float) -> HealthResult:
        host = url.split("://", 1)[-1].split(":", 1)[0]
        container = self.containers.get(host)
        if container is not None and container.labels.get(LABEL_DIGEST) in self.bad_digests:
            self.calls.append(f"health:{url}")
            return HealthResult(False, "HTTP 500")
        return await super().check_health(url, timeout_seconds)


def _inline_service_deploy(job: dict[str, Any]) -> None:
    run_sync(run_service_deploy(job))


def _inline_service_cleanup(job: dict[str, Any]) -> None:
    run_sync(run_service_cleanup(job))


def _inline_app_backup(job: dict[str, Any]) -> None:
    run_sync(run_app_backup(job))


def _digest(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode()).hexdigest()


@dataclass
class World:
    db: RuntimeDb
    redis_url: str
    root: Path
    app: FastAPI
    owner: Actor
    it_admin: Actor
    project: dict[str, Any]
    application: dict[str, Any]
    containers: Containers = field(default_factory=Containers)
    backups: DbBackups | None = None
    outsider: Actor | None = None  # 同部門、不是 Project 成員（只有 DSL 的預設角色）

    @property
    def url(self) -> str:
        return self.db.database_url

    @property
    def application_id(self) -> uuid.UUID:
        return uuid.UUID(self.application["id"])

    @property
    def code(self) -> str:
        return str(self.application["code"])

    @property
    def schema(self) -> str:
        return f"app_{self.code}"

    @contextmanager
    def worker(self) -> Iterator[None]:
        assert self.backups is not None
        deploy_settings = DeployWorkerSettings(
            database_url=self.url,
            redis_url=self.redis_url,
            runtime_internal_secret=SecretStr(TEST_INTERNAL_SECRET),
            secrets_encryption_key=SecretStr(SECRET_KEY),
            service_signing_secret=SecretStr(SIGNING_SECRET),
            code_service_database_url_template=SecretStr(DB_TEMPLATE),
            code_service_deploy_poll_seconds=0.05,
            prod_health_check_retries=2,
            prod_health_check_timeout_seconds=1,
            app_backup_keep=2,
            app_backup_poll_seconds=0.05,
        )
        service_settings = ServiceDeploySettings(
            redis_url=self.redis_url,
            secrets_encryption_key=SecretStr(SECRET_KEY),
            code_service_network=NETWORK,
            code_service_health_timeout_seconds=1,
            code_service_registry=REGISTRY,
        )
        backup_settings = AppBackupSettings(
            database_url=self.url, redis_url=self.redis_url, backup_dir=BACKUP_DIR
        )
        previous = celery_app.conf.task_always_eager
        celery_app.conf.task_always_eager = True
        try:
            with (
                override_deploy_runtime(
                    settings=deploy_settings,
                    client_factory=lambda: runtime_client(self.db, self.redis_url),
                    dispatch_service_deploy=_inline_service_deploy,
                    dispatch_service_cleanup=_inline_service_cleanup,
                    dispatch_app_backup=_inline_app_backup,
                ),
                override_service_deploys(
                    settings=service_settings, container_factory=self.containers.factory
                ),
                override_app_backups(commands=self.backups, settings=backup_settings),
            ):
                yield
        finally:
            celery_app.conf.task_always_eager = previous

    async def version(
        self,
        *,
        dsl: dict[str, Any] | None = None,
        service_seed: str | None = None,
        migrations: bool | None = False,
    ) -> uuid.UUID:
        services: dict[str, Any] = {}
        if service_seed is not None:
            digest = _digest(service_seed)
            entry: dict[str, Any] = {
                "kind": "api",
                "image": f"{REGISTRY}/apps/{self.code}/{SERVICE}@{digest}",
                "image_digest": digest,
                "port": 8000,
                "health_path": "/healthz",
                "required_secrets": ["HR_API_KEY"],
            }
            if migrations is not None:
                entry["migrations"] = migrations
            services[SERVICE] = entry
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                version = await create_app_version(
                    session,
                    self.application_id,
                    dsl or dsl_for(self.code),
                    created_by=self.owner.id,
                    change_summary="測試版本",
                    services=services,
                )
                version_id = version.id
                await session.commit()
                return version_id
        finally:
            await engine.dispose()

    async def deploy(
        self, version_id: uuid.UUID, *, triggered_by: str = "release", **kwargs: Any
    ) -> Deployment:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:  # 預設 expire_on_commit=True 也要能用
                with self.worker():
                    return await deploy_production(
                        session,
                        self.application_id,
                        version_id,
                        triggered_by=triggered_by,
                        actor_id=self.owner.id,
                        **kwargs,
                    )
        finally:
            await engine.dispose()

    async def rollback(
        self, version_id: uuid.UUID, *, reason: str = "觀察期內錯誤率上升"
    ) -> Deployment:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:  # 預設 expire_on_commit=True 也要能用
                with self.worker():
                    return await rollback_production(
                        session,
                        self.application_id,
                        version_id,
                        triggered_by="maintenance",
                        reason=reason,
                        actor_id=None,
                    )
        finally:
            await engine.dispose()

    async def set_secret(self, value: str, *, environment: str) -> None:
        with self.worker():
            response = await self.it_admin.client.put(
                f"{API}/applications/{self.application_id}/secrets",
                headers=self.it_admin.headers,
                params={"environment": environment},
                json={"secrets": {"HR_API_KEY": value}},
            )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["environment"] == environment

    async def load(self) -> tuple[Application, list[Deployment]]:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                application = await session.get(Application, self.application_id)
                assert application is not None
                deployments = list(
                    (
                        await session.scalars(
                            select(Deployment)
                            .where(Deployment.application_id == self.application_id)
                            .order_by(Deployment.created_at)
                        )
                    ).all()
                )
                return application, deployments
        finally:
            await engine.dispose()

    async def meta_versions(self) -> list[int]:
        rows = await fetch_all(
            self.url,
            f'SELECT version FROM "{self.schema}".schema_meta ORDER BY id',  # noqa: S608
        )
        return [int(r["version"]) for r in rows]

    async def events(self, event_type: str) -> list[dict[str, Any]]:
        engine = create_async_engine(self.url)
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    select(TaskEvent.payload)
                    .where(
                        TaskEvent.project_id == uuid.UUID(self.project["id"]),
                        TaskEvent.event_type == event_type,
                    )
                    .order_by(TaskEvent.id)
                )
                return [row.payload for row in rows]
        finally:
            await engine.dispose()

    async def audits(self, action: str) -> list[dict[str, Any]]:
        return [
            row.details
            for row in await audit_rows(self.url, action=action)
            if row.resource_id == str(self.application_id)
        ]


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = runtime_db.database_url
    apps: list[FastAPI] = []
    runtime_app = make_runtime_app(runtime_db, redis_url)

    def configure(app: FastAPI) -> None:
        # /me/inbox 與 Dashboard 經 runtime 內部介面（程序內的 runtime app）
        app.state.runtime_transport = httpx.ASGITransport(app=runtime_app)
        apps.append(app)

    async with make_auth_client(
        configure=configure,
        secrets_encryption_key=SECRET_KEY,
        attachment_root=str(tmp_path),
        runtime_internal_secret=TEST_INTERNAL_SECRET,
    ) as client:
        dept = await create_department(db)
        owner = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        it_admin = await sign_in(client, await create_user_in(db, dept, IT_ADMIN))
        created = await owner.post(PROJECTS, {"name": "正式環境專案"})
        assert created.status_code == 201, created.text
        project = created.json()["data"]
        application = (await owner.get(f"{PROJECTS}/{project['id']}/application")).json()["data"]
        world = World(
            runtime_db, redis_url, tmp_path, apps[0], owner, it_admin, project, application
        )
        world.backups = DbBackups(db)
        world.outsider = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        try:
            yield world
        finally:
            await dispose_runtime_app(runtime_app)


@pytest.fixture(autouse=True)
def _fast_health_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ProductionHealthStep, "retry_interval_seconds", 0.0)


# ---- 備份 → 套用 → 服務 → 健康 → 切換 ----


async def test_first_production_deploy_publishes_application(world: World) -> None:
    v1 = await world.version()
    release_request = uuid.uuid4()
    deployment = await world.deploy(v1, release_request_id=release_request)
    assert deployment.status == "succeeded", deployment.log
    assert deployment.environment == "production" and deployment.triggered_by == "release"
    assert deployment.release_request_id == release_request
    # 第一次發布還沒有正式 schema：備份略過，不產生檔案
    assert deployment.plan["backup"]["status"] == "skipped" and deployment.backup_path is None
    assert deployment.plan["health"]["runtime"]["status"] == "ok"
    assert world.backups is not None and world.backups.schema_dumps == []

    application, _ = await world.load()
    assert application.current_version_id == v1 and application.status == "published"
    assert application.published_at is not None and application.test_version_id is None
    assert await world.meta_versions() == [1]

    [audit] = await world.audits("application.production_deployed")
    assert audit["result"] == "succeeded" and audit["triggered_by"] == "release"
    assert audit["environment"] == "production"
    assert audit["release_request_id"] == str(release_request)
    [completed] = await world.events("deploy.completed")
    assert completed["environment"] == "production" and completed["version"] == 1


async def test_later_deploys_back_up_and_keep_the_latest_backups(world: World) -> None:
    v1 = await world.version()
    first = await world.deploy(v1)
    published_at = (await world.load())[0].published_at
    v2, v3 = await world.version(), await world.version()
    second = await world.deploy(v2)
    third = await world.deploy(v3)
    for deployment in (second, third):
        assert deployment.status == "succeeded", deployment.log
        assert deployment.backup_path == f"{BACKUP_DIR}/apps/{world.code}/{deployment.id}.dump"
        assert deployment.plan["backup"]["status"] == "succeeded"
    assert world.backups is not None
    assert [schema for schema, _ in world.backups.schema_dumps] == [world.schema] * 2
    assert first.backup_path is None

    application, _ = await world.load()
    assert application.current_version_id == v3 and application.published_at == published_at
    # 第四次部署：保留最近 2 份（APP_BACKUP_KEEP），最舊的刪掉
    v4 = await world.version()
    fourth = await world.deploy(v4)
    assert world.backups.deleted == [second.backup_path]
    assert fourth.plan["backup"]["removed"] == [f"{second.id}.dump"]


async def test_backup_failure_does_not_touch_schema(world: World) -> None:
    await world.deploy(await world.version())
    assert world.backups is not None
    world.backups.fail_with = "pg_dump 失敗（結束碼 1）：disk full"
    dsl = dsl_for(world.code)
    entity = next(e for e in dsl["entities"] if e["code"] == "work_request")
    entity["fields"].append({"code": "remark", "name": "備註", "type": "string"})
    v2 = await world.version(dsl=dsl)
    deployment = await world.deploy(v2)

    assert deployment.status == "failed"
    last = deployment.log[-1]
    assert last["event"] == "pre_step_failed:backup" and last["error_code"] == "APP_BACKUP_FAILED"
    assert "disk full" in last["message"] and deployment.backup_path is None
    assert "operations" not in deployment.plan  # runtime 完全沒被呼叫
    assert await world.meta_versions() == [1]
    columns = await fetch_all(
        world.url,
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = $1 AND column_name = 'remark'",
        world.schema,
    )
    assert columns == []
    application, deployments = await world.load()
    assert application.current_version_id != v2
    assert len(deployments) == 2  # 沒有自動回復（schema 沒動）


async def test_service_with_own_migration_cannot_go_to_production(world: World) -> None:
    v1 = await world.version(service_seed="m1", migrations=True)
    deployment = await world.deploy(v1)
    assert deployment.status == "failed"
    assert deployment.log[-1]["error_code"] == "SERVICE_MIGRATION_UNSUPPORTED"
    assert deployment.log[-1]["fields"] == [SERVICE]
    assert world.backups is not None and world.backups.dumps == []
    assert world.containers.started == []
    assert not await fetch_all(
        world.url, "SELECT 1 FROM pg_namespace WHERE nspname = $1", world.schema
    )
    [audit] = await world.audits("application.production_deployed")
    assert audit["error_code"] == "SERVICE_MIGRATION_UNSUPPORTED"

    # P5-e1 之前建立、沒有 migrations 標記的 api 服務：無法確認，同樣擋下
    legacy = await world.version(service_seed="m2", migrations=None)
    assert (await world.deploy(legacy)).log[-1]["error_code"] == "SERVICE_MIGRATION_UNSUPPORTED"
    assert services_with_own_migrations({"page": {"kind": "page"}}) == []
    assert services_with_own_migrations({"api": {"kind": "api", "migrations": False}}) == []


# ---- 部署當下的自動回復 ----


async def test_health_failure_rolls_back_to_previous_production_version(world: World) -> None:
    await world.set_secret(PROD_KEY, environment="production")
    v1 = await world.version(service_seed="good")
    assert (await world.deploy(v1)).status == "succeeded"
    [good] = world.containers.started
    world.containers.bad_digests.add(_digest("bad"))
    v2 = await world.version(service_seed="bad")
    failed = await world.deploy(v2)

    assert failed.status == "failed"
    assert failed.log[-1]["event"] == "step_failed:services"
    assert failed.log[-1]["error_code"] == "SERVICE_HEALTH_CHECK_FAILED"
    assert failed.backup_path is not None  # 套用之前有備份
    application, deployments = await world.load()
    assert application.current_version_id == v1  # 沒有切換
    rollback = deployments[-1]
    assert rollback.triggered_by == "auto_rollback" and rollback.environment == "production"
    assert rollback.app_version_id == v1 and rollback.rollback_from == v2
    assert rollback.rollback_reason is not None
    assert rollback.rollback_reason.startswith("SERVICE_HEALTH_CHECK_FAILED")
    assert rollback.status == "succeeded", rollback.log
    assert rollback.plan["dry_run"]["status"] == "planned"
    assert rollback.backup_path is not None
    # 上一版的 container 還在跑：沿用，沒有重建；壞掉的新版已移除
    assert rollback.plan["services"][SERVICE]["status"] == "reused"
    assert good.name in world.containers.containers
    assert len(world.containers.containers) == 1

    [rolled] = await world.events("deploy.rolled_back")
    assert rolled["environment"] == "production"
    assert (rolled["from_version"], rolled["to_version"]) == (2, 1)
    [audit] = await world.audits("application.production_rolled_back")
    assert audit["triggered_by"] == "auto_rollback" and audit["result"] == "succeeded"
    assert audit["rollback_reason"].startswith("SERVICE_HEALTH_CHECK_FAILED")


async def test_runtime_health_failure_also_rolls_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    v1 = await world.version()
    assert (await world.deploy(v1)).status == "succeeded"
    original = ProductionHealthStep._fetch
    failures = {"left": 2}  # PROD_HEALTH_CHECK_RETRIES=2：新版的兩次都失敗，回復那次正常

    async def flaky(self: ProductionHealthStep, code: str) -> AppHealth:
        health = await original(self, code)
        if failures["left"] > 0:
            failures["left"] -= 1
            return health.model_copy(update={"status": "error", "error": "查詢逾時"})
        return health

    monkeypatch.setattr(ProductionHealthStep, "_fetch", flaky)
    v2 = await world.version()
    failed = await world.deploy(v2)
    assert failed.status == "failed"
    assert failed.log[-1]["error_code"] == "APP_HEALTH_CHECK_FAILED"
    assert failed.plan["health"]["attempts"] == 2
    application, deployments = await world.load()
    assert application.current_version_id == v1
    assert deployments[-1].triggered_by == "auto_rollback"
    assert deployments[-1].status == "succeeded", deployments[-1].log


async def test_first_deploy_failure_only_marks_failed(world: World) -> None:
    await world.set_secret(PROD_KEY, environment="production")
    world.containers.bad_digests.add(_digest("broken"))
    v1 = await world.version(service_seed="broken")
    deployment = await world.deploy(v1)
    assert deployment.status == "failed"
    application, deployments = await world.load()
    assert application.current_version_id is None and application.status != "published"
    assert application.published_at is None
    assert len(deployments) == 1  # 沒有上一版，不建立回復部署
    assert world.containers.containers == {}
    assert await world.events("deploy.rolled_back") == []


async def test_only_one_production_deployment_at_a_time(world: World) -> None:
    v1 = await world.version()
    engine = create_async_engine(world.url)
    try:
        async with AsyncSession(engine) as session:
            session.add(
                Deployment(
                    application_id=world.application_id,
                    app_version_id=v1,
                    environment="production",
                    status="running",
                    triggered_by="release",
                )
            )
            await session.commit()
    finally:
        await engine.dispose()
    with pytest.raises(AppError) as caught:
        await world.deploy(v1)
    assert caught.value.status_code == 409 and caught.value.code == "DEPLOYMENT_IN_PROGRESS"
    # 部分唯一索引：資料庫層也只允許一筆 queued／running 的正式部署
    with pytest.raises(asyncpg.UniqueViolationError):
        conn = await asyncpg.connect(world.url.replace("postgresql+asyncpg://", "postgresql://"))
        try:
            await conn.execute(
                "INSERT INTO deployments (application_id, app_version_id, environment, status, "
                "triggered_by) VALUES ($1, $2, 'production', 'queued', 'release')",
                world.application_id,
                v1,
            )
        finally:
            await conn.close()


# ---- 手動／觀察期回復 ----


async def test_rollback_production(world: World) -> None:
    v1, v2 = await world.version(), await world.version()
    await world.deploy(v1)
    await world.deploy(v2)
    never = await world.version()

    with pytest.raises(AppError) as current:
        await world.rollback(v2)
    assert current.value.status_code == 409
    with pytest.raises(AppError) as unknown:
        await world.rollback(never)
    assert unknown.value.status_code == 409 and "從來沒有" in unknown.value.message

    deployment = await world.rollback(v1)
    assert deployment.status == "succeeded", deployment.log
    assert deployment.triggered_by == "maintenance" and deployment.rollback_from == v2
    assert deployment.rollback_reason == "觀察期內錯誤率上升"
    assert deployment.backup_path is not None and deployment.plan["dry_run"]["status"] == "planned"
    application, _ = await world.load()
    assert application.current_version_id == v1
    [audit] = await world.audits("application.production_rolled_back")
    assert audit["triggered_by"] == "maintenance" and audit["backup_path"] == deployment.backup_path
    assert audit["rollback_reason"] == "觀察期內錯誤率上升"


async def test_rollback_is_blocked_when_types_are_incompatible(world: World) -> None:
    base = dsl_for(world.code)
    entity = next(e for e in base["entities"] if e["code"] == "work_request")
    entity["fields"].append({"code": "remark", "name": "備註", "type": "string"})
    v1 = await world.version(dsl=base)
    await world.deploy(v1)
    v2 = await world.version()
    await world.deploy(v2)
    # 型別不同的「舊版」：正式環境往前部署時就擋（ADR-0020），這裡直接補一筆成功紀錄模擬它曾經上線
    incompatible = dsl_for(world.code)
    entity = next(e for e in incompatible["entities"] if e["code"] == "work_request")
    entity["fields"].append({"code": "remark", "name": "備註", "type": "integer"})
    v_bad = await world.version(dsl=incompatible)
    engine = create_async_engine(world.url)
    try:
        async with AsyncSession(engine) as session:
            session.add(
                Deployment(
                    application_id=world.application_id,
                    app_version_id=v_bad,
                    environment="production",
                    status="succeeded",
                    triggered_by="release",
                )
            )
            await session.commit()
    finally:
        await engine.dispose()

    deployment = await world.rollback(v_bad)
    assert deployment.status == "failed"
    assert deployment.log[-1]["event"] == "pre_step_failed:dry_run"
    assert deployment.log[-1]["error_code"] == "DEPLOYMENT_REJECTED"
    assert deployment.log[-1]["fields"][0]["code"] == "type_changed"
    assert await world.meta_versions() == [1, 2]
    application, _ = await world.load()
    assert application.current_version_id == v2


# ---- 正式環境的憑證與簽章金鑰 ----


async def test_production_secrets_and_signing_key_only_reach_production_containers(
    world: World,
) -> None:
    await world.set_secret(TEST_KEY, environment="test")
    await world.set_secret(PROD_KEY, environment="production")
    version = await world.version(service_seed="svc")
    with world.worker():
        response = await world.owner.post(
            f"{API}/applications/{world.application_id}/deployments",
            {"app_version_id": str(version)},
        )
    assert response.status_code == 202, response.text
    assert response.json()["data"]["status"] == "succeeded"
    assert (await world.deploy(version)).status == "succeeded"

    test_spec, prod_spec = world.containers.started
    test_env, prod_env = dict(test_spec.environment), dict(prod_spec.environment)
    assert test_env["HR_API_KEY"] == TEST_KEY and prod_env["HR_API_KEY"] == PROD_KEY
    assert PROD_KEY not in test_env.values() and TEST_KEY not in prod_env.values()
    assert prod_env["JB_ONE_SIGNING_KEY"] == derive_app_signing_key(
        SIGNING_SECRET, world.code, "production"
    )
    assert test_env["JB_ONE_SIGNING_KEY"] == derive_app_signing_key(SIGNING_SECRET, world.code)
    assert prod_env["JB_ONE_SIGNING_KEY"] != test_env["JB_ONE_SIGNING_KEY"]
    assert prod_env["APP_DB_SCHEMA"] == world.schema
    assert test_env["APP_DB_SCHEMA"] == f"{world.schema}_test"
    assert prod_env["DATABASE_URL"] == DB_TEMPLATE.format(role=world.schema, code=world.code)
    assert prod_spec.name.startswith("jb-one-svc-prod-") and not test_spec.name.startswith(
        "jb-one-svc-prod-"
    )
    assert prod_spec.labels[LABEL_ENVIRONMENT] == "production"
    assert test_spec.labels[LABEL_ENVIRONMENT] == "test"
    # 兩個環境的 container 並存，正式部署的清理不會移除測試環境的
    assert set(world.containers.containers) == {test_spec.name, prod_spec.name}

    application, _ = await world.load()
    assert application.test_version_id == version and application.current_version_id == version
    assert application.status == "published"


async def test_missing_production_secret_waits_then_deploys(world: World) -> None:
    await world.set_secret(TEST_KEY, environment="test")  # 只有測試環境的不算
    version = await world.version(service_seed="svc")
    deployment = await world.deploy(version)
    assert deployment.status == "waiting_secrets"
    assert "正式環境" in deployment.log[-1]["message"]
    assert world.containers.started == []

    listed = await world.it_admin.client.get(
        f"{API}/applications/{world.application_id}/secrets",
        headers=world.it_admin.headers,
        params={"environment": "production"},
    )
    data = listed.json()["data"]
    assert data["environment"] == "production" and data["missing"] == ["HR_API_KEY"]

    await world.set_secret(PROD_KEY, environment="production")
    application, deployments = await world.load()
    assert deployments[-1].status == "succeeded", deployments[-1].log
    assert application.current_version_id == version
    [spec] = world.containers.started
    assert dict(spec.environment)["HR_API_KEY"] == PROD_KEY


# ---- 沒有公開端點能建立正式部署 ----


async def test_no_public_endpoint_creates_production_deployments(world: World) -> None:
    version = await world.version()
    response = await world.owner.post(
        f"{API}/applications/{world.application_id}/deployments",
        {"app_version_id": str(version), "environment": "production"},
    )
    assert response.status_code == 422
    _, deployments = await world.load()
    assert deployments == []

    schema = world.app.openapi()
    create = schema["components"]["schemas"]["DeploymentCreate"]["properties"]["environment"]
    assert create.get("const", create.get("enum", [None])[0]) == "test"
    assert "production" not in str(create)
    # 任何會改變狀態的端點，request body 都不允許 environment=production
    for path, methods in schema["paths"].items():
        assert "production" not in path and "/prod/" not in path, path
        for method, operation in methods.items():
            if method == "get":
                continue
            body = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
            ref = body.get("schema", {}).get("$ref", "")
            if not ref:
                continue
            component = schema["components"]["schemas"][ref.rsplit("/", 1)[-1]]
            environment = component.get("properties", {}).get("environment")
            if environment is not None:
                assert "production" not in str(environment), (method, path)


# ---- api 的可見性：應用資料、我的待簽與我的應用 ----


async def test_application_data_inbox_environment_and_my_apps(world: World) -> None:
    assert world.outsider is not None
    v1 = await world.version()
    with world.worker():
        response = await world.owner.post(
            f"{API}/applications/{world.application_id}/deployments", {"app_version_id": str(v1)}
        )
    assert response.status_code == 202 and response.json()["data"]["status"] == "succeeded"

    async def my_apps(actor: Actor) -> int:
        data = (await actor.get(f"{API}/me/inbox")).json()["data"]
        summary = (await actor.get(f"{API}/dashboard/summary")).json()["data"]
        assert summary["my_apps_count"] == data["my_apps_count"]
        return int(data["my_apps_count"])

    async def mine(actor: Actor) -> set[str]:
        response = await actor.get(f"{API}/applications", mine="true", q=world.code)
        return {a["code"] for a in response.json()["data"]}

    # 只部署到測試環境：Project 成員（owner）算得到，非成員（只有預設角色）算不到
    owner_before, outsider_before = await my_apps(world.owner), await my_apps(world.outsider)
    assert await mine(world.outsider) == set()
    test_inbox = (await world.outsider.get(f"{API}/me/inbox", environment="test")).json()["data"]
    assert test_inbox["environment"] == "test"
    assert world.code in {a["code"] for a in test_inbox["apps"]}

    deployment = await world.deploy(v1)
    assert deployment.status == "succeeded"
    # 發布後：非成員也算得到（正式環境的預設角色），owner 不重複計算；「我的應用」列表也有它，
    # 但一般列表的可見性不變（看不到所屬 Project 的人照樣看不到）
    assert await my_apps(world.outsider) == outsider_before + 1
    assert await mine(world.outsider) == {world.code}
    everything = await world.outsider.get(f"{API}/applications", q=world.code)
    assert everything.json()["data"] == []
    assert await my_apps(world.owner) == owner_before
    prod_inbox = (await world.outsider.get(f"{API}/me/inbox", environment="production")).json()
    assert prod_inbox["data"]["environment"] == "production"
    assert world.code in {a["code"] for a in prod_inbox["data"]["apps"]}
    # 有任何已發布的應用時，不指定環境就是正式環境
    assert (await world.outsider.get(f"{API}/me/inbox")).json()["data"]["environment"] == (
        "production"
    )

    data = (await world.owner.get(f"{API}/applications/{world.application_id}")).json()["data"]
    assert data["status"] == "published" and data["current_version_id"] == str(v1)
    assert data["current_version"] == 1 and data["published_at"] is not None
    assert data["production_environment_status"] == "succeeded"
    assert data["production_deployed_at"] is not None
    listed = (await world.owner.get(f"{API}/applications", status="published")).json()["data"]
    assert world.code in {a["code"] for a in listed}
    deployments = (
        await world.owner.get(f"{API}/applications/{world.application_id}/deployments")
    ).json()["data"]
    production = [d for d in deployments if d["environment"] == "production"]
    assert production and production[0]["triggered_by"] == "release"
    assert {d["triggered_by"] for d in deployments if d["environment"] == "test"} == {"user"}

    # 之後的測試部署不會把狀態改回 testing
    v2 = await world.version()
    with world.worker():
        again = await world.owner.post(
            f"{API}/applications/{world.application_id}/deployments", {"app_version_id": str(v2)}
        )
    assert again.json()["data"]["status"] == "succeeded"
    application, _ = await world.load()
    assert application.status == "published" and application.current_version_id == v1
    assert application.test_version_id == v2
