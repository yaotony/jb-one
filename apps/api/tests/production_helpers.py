"""正式環境測試共用的世界（P5-e1 #139 建立；P5-e2 #77 抽出給發布申請測試共用）。

真 PostgreSQL／Redis＋runtime ASGI；程式碼服務 container 用 `FakeContainerRuntime`
（可依 image digest 讓健康檢查失敗）；ops-worker 的 pg_dump 用 `FakeBackupCommands`
（schema 是否存在查真的資料庫）。sandbox 與 ops 佇列的工作都在程序內直接執行，Celery 任務用 eager。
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

from app.core.permissions import GENERAL_USER, IT_ADMIN
from app.models import Application, Deployment, TaskEvent
from app.services.app_versions import create_app_version
from jb_one_sandbox import HealthResult
from jb_one_sandbox.containers import LABEL_DIGEST
from jb_one_sandbox.testing import FakeContainerRuntime
from jb_one_worker._async import run_sync
from jb_one_worker.backups.app_schema import AppBackupSettings, override_app_backups, run_app_backup
from jb_one_worker.backups.testing import FakeBackupCommands
from jb_one_worker.celery_app import celery_app
from jb_one_worker.deploy_runtime import DeployWorkerSettings, override_deploy_runtime
from jb_one_worker.production import (
    deploy_production,
    rollback_production,
)
from jb_one_worker.service_deploys import (
    ServiceDeploySettings,
    override_service_deploys,
    run_service_cleanup,
    run_service_deploy,
    run_service_probe,
    run_service_restart,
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
)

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


def inline_service_probe(job: dict[str, Any]) -> None:
    """觀察期的服務探測（P7-h #60）在程序內直接執行。"""
    run_sync(run_service_probe(job))


def inline_service_restart(job: dict[str, Any]) -> None:
    """白名單動作的重啟服務（P7-h #60）在程序內直接執行。"""
    run_sync(run_service_restart(job))


def digest(seed: str) -> str:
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
    department_id: uuid.UUID | None = None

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
                    dispatch_service_probe=inline_service_probe,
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
            image_digest = digest(service_seed)
            entry: dict[str, Any] = {
                "kind": "api",
                "image": f"{REGISTRY}/apps/{self.code}/{SERVICE}@{image_digest}",
                "image_digest": image_digest,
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
        world.department_id = dept
        try:
            yield world
        finally:
            await dispose_runtime_app(runtime_app)
