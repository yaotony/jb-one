"""部署任務（#82）：worker 呼叫 runtime 內部介面，更新部署、版本、應用狀態並寫稽核。

runtime app 在 worker 自己的 event loop 裡建立（`override_deploy_runtime(client_factory=...)`），
用 `httpx.ASGITransport` 呼叫，所以不需要真的啟動 runtime 服務。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import GENERAL_USER
from app.models import Application, AppVersion, Deployment
from jb_one_runtime.contracts import INVALIDATION_CHANNEL
from jb_one_worker.celery_app import celery_app
from jb_one_worker.deploy_runtime import (
    DeployWorkerSettings,
    open_deploy_resources,
    override_deploy_runtime,
)
from jb_one_worker.deploy_tasks import enqueue_deployment
from jb_one_worker.deploys import (
    DeployContext,
    DeploymentRunner,
    DeployStepError,
    run_deployment,
)
from tests.application_helpers import application_of, dsl_for, make_version
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, make_project, sign_in
from tests.runtime_helpers import (
    TEST_INTERNAL_SECRET,
    RuntimeDb,
    execute,
    fetch_all,
    runtime_client,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

API = "/api/v1"


@dataclass
class World:
    db: RuntimeDb
    redis_url: str
    app: FastAPI
    owner: Actor
    application: dict[str, Any]

    @property
    def code(self) -> str:
        return str(self.application["code"])

    @property
    def application_id(self) -> uuid.UUID:
        return uuid.UUID(self.application["id"])

    @property
    def schema(self) -> str:
        return f"app_{self.code}_test"

    async def version(self, dsl: dict[str, Any] | None = None) -> uuid.UUID:
        return await make_version(
            self.db.database_url, self.application, dsl=dsl or dsl_for(self.code)
        )

    async def queue(self, version_id: uuid.UUID) -> uuid.UUID:
        """用平台 API 建立 queued 的部署（交付 worker 的動作被換成只記錄）。"""
        response = await self.owner.post(
            f"{API}/applications/{self.application_id}/deployments",
            {"app_version_id": str(version_id)},
        )
        assert response.status_code == 202, response.text
        return uuid.UUID(response.json()["data"]["id"])

    def settings(self) -> DeployWorkerSettings:
        return DeployWorkerSettings(
            database_url=self.db.database_url,
            redis_url=self.redis_url,
            runtime_internal_secret=SecretStr(TEST_INTERNAL_SECRET),
        )

    @contextmanager
    def worker(self, *, client_factory: Any = None) -> Iterator[None]:
        with override_deploy_runtime(
            settings=self.settings(),
            client_factory=client_factory or (lambda: runtime_client(self.db, self.redis_url)),
        ):
            yield

    async def run(self, deployment_id: uuid.UUID) -> str:
        with self.worker():
            return await run_deployment(deployment_id)

    async def load(self) -> tuple[Application, list[AppVersion]]:
        engine = create_async_engine(self.db.database_url)
        try:
            async with AsyncSession(engine) as session:
                application = await session.get(Application, self.application_id)
                assert application is not None
                versions = (
                    await session.scalars(
                        select(AppVersion)
                        .where(AppVersion.application_id == self.application_id)
                        .order_by(AppVersion.version)
                    )
                ).all()
                return application, list(versions)
        finally:
            await engine.dispose()

    async def deployment(self, deployment_id: uuid.UUID) -> Deployment:
        engine = create_async_engine(self.db.database_url)
        try:
            async with AsyncSession(engine) as session:
                found = await session.get(Deployment, deployment_id)
                assert found is not None
                return found
        finally:
            await engine.dispose()


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[World]:
    holder: list[FastAPI] = []

    def configure(app: FastAPI) -> None:
        app.state.enqueue_deployment = lambda _id: None
        holder.append(app)

    async with make_auth_client(configure=configure) as client:
        owner = await sign_in(
            client, await create_user(runtime_db.database_url, roles=(GENERAL_USER,))
        )
        project = await make_project(owner, "部署任務")
        application = await application_of(owner, project)
        yield World(runtime_db, redis_url, holder[-1], owner, application)


async def _audit(world: World) -> list[Any]:
    rows = await audit_rows(world.db.database_url, action="application.deployed")
    return [row for row in rows if row.resource_id == str(world.application_id)]


async def test_successful_deployment_updates_everything_and_publishes_invalidation(
    world: World,
) -> None:
    v1, v2 = await world.version(), None
    deployment_id = await world.queue(v1)
    redis = Redis.from_url(world.redis_url, decode_responses=True)
    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe(INVALIDATION_CHANNEL)
        await pubsub.get_message(timeout=1)  # 訂閱確認

        assert await world.run(deployment_id) == "succeeded"

        message: dict[str, Any] | None = None
        deadline = time.monotonic() + 3
        while message is None and time.monotonic() < deadline:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
        assert message is not None, "沒有收到快取失效通知"
        assert json.loads(message["data"]) == {
            "code": world.code,
            "application_id": str(world.application_id),
        }
    finally:
        await pubsub.aclose()
        await redis.aclose()

    deployment = await world.deployment(deployment_id)
    assert deployment.status == "succeeded"
    assert deployment.started_at is not None and deployment.completed_at is not None
    assert deployment.plan["status"] == "applied" and deployment.plan["operations"]
    assert deployment.plan["destructive"] == [] and deployment.plan["is_rollback"] is False
    assert [entry["event"] for entry in deployment.log] == ["queued", "started", "succeeded"]
    application, versions = await world.load()
    assert application.test_version_id == v1 and application.status == "testing"
    assert [v.status for v in versions] == ["deployed"]
    assert [
        row["version"]
        for row in await fetch_all(
            world.db.database_url,
            f'SELECT version FROM "{world.schema}".schema_meta',  # noqa: S608
        )
    ] == [1]
    [meta] = await fetch_all(
        world.db.database_url,
        f'SELECT deployment_id FROM "{world.schema}".schema_meta',  # noqa: S608
    )
    assert meta["deployment_id"] == deployment_id

    [entry] = await _audit(world)
    assert entry.user_id == world.owner.id
    assert entry.details["result"] == "succeeded" and entry.details["version"] == 1
    assert entry.details["deployment_id"] == str(deployment_id)
    assert entry.details["app_version_id"] == str(v1)
    assert entry.details["rollback_from"] is None
    assert entry.details["operations_count"] == len(deployment.plan["operations"])
    assert entry.details["destructive_count"] == 0 and "error_code" not in entry.details

    # 第二個版本：舊版本改 superseded
    v2 = await world.version()
    second = await world.queue(v2)
    assert await world.run(second) == "succeeded"
    application, versions = await world.load()
    assert application.test_version_id == v2
    assert [v.status for v in versions] == ["superseded", "deployed"]

    # 切回 v1：部署記 rollback_from，版本狀態對調
    back = await world.queue(v1)
    assert (await world.deployment(back)).rollback_from == v2
    assert await world.run(back) == "succeeded"
    application, versions = await world.load()
    assert application.test_version_id == v1
    assert [v.status for v in versions] == ["deployed", "superseded"]
    assert (await world.deployment(back)).plan["is_rollback"] is True
    last = (await _audit(world))[-1]
    assert last.details["rollback_from"] == str(v2)


async def test_destructive_change_fails_and_leaves_version_and_application_untouched(
    world: World,
) -> None:
    v1 = await world.version()
    assert await world.run(await world.queue(v1)) == "succeeded"
    await execute(
        world.db.database_url,
        f'INSERT INTO "{world.schema}".work_request (created_by, title) '  # noqa: S608
        "VALUES (gen_random_uuid(), 'x')",
    )
    changed = dsl_for(world.code)
    description = next(f for f in changed["entities"][0]["fields"] if f["code"] == "description")
    description["type"] = "string"
    description["max_length"] = 100
    v2 = await world.version(changed)
    deployment_id = await world.queue(v2)

    assert await world.run(deployment_id) == "failed"

    deployment = await world.deployment(deployment_id)
    assert deployment.status == "failed" and deployment.completed_at is not None
    assert deployment.plan["status"] == "rejected"
    last = deployment.log[-1]
    assert last["event"] == "rejected" and last["level"] == "error"
    assert last["message"] == "有破壞性變更，部署未套用"
    [field] = last["fields"]
    assert (field["entity"], field["field"], field["code"]) == (
        "work_request",
        "description",
        "type_changed",
    )
    assert "description" in field["message"] and field["suggestion"]
    application, versions = await world.load()
    assert application.test_version_id == v1  # test_version 不變
    assert [v.status for v in versions] == ["deployed", "validated"]
    assert (
        len(
            await fetch_all(
                world.db.database_url,
                f'SELECT 1 FROM "{world.schema}".schema_meta',  # noqa: S608
            )
        )
        == 1
    )
    failed = (await _audit(world))[-1]
    assert failed.details["result"] == "failed"
    assert failed.details["error_code"] == "DEPLOYMENT_REJECTED"
    assert failed.details["destructive_count"] == 1


async def test_runtime_unreachable_fails_without_leaking_url_or_secret(world: World) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(refuse), base_url="http://runtime-secret-host:8001"
        )

    deployment_id = await world.queue(await world.version())
    with world.worker(client_factory=factory):
        assert await run_deployment(deployment_id) == "failed"

    deployment = await world.deployment(deployment_id)
    assert deployment.status == "failed"
    last = deployment.log[-1]
    assert last["error_code"] == "RUNTIME_UNAVAILABLE" and "ConnectError" in last["message"]
    text = json.dumps(deployment.log)
    assert "runtime-secret-host" not in text and TEST_INTERNAL_SECRET not in text
    application, versions = await world.load()
    assert application.test_version_id is None and application.status == "draft"
    assert [v.status for v in versions] == ["validated"]
    assert (await _audit(world))[-1].details["error_code"] == "RUNTIME_UNAVAILABLE"


async def test_runtime_http_error_is_recorded(world: World) -> None:
    deployment_id = await world.queue(await world.version())
    wrong_secret = DeployWorkerSettings(
        database_url=world.db.database_url,
        redis_url=world.redis_url,
        runtime_internal_secret=SecretStr("x" * 40),
    )
    with override_deploy_runtime(
        settings=wrong_secret, client_factory=lambda: runtime_client(world.db, world.redis_url)
    ):
        assert await run_deployment(deployment_id) == "failed"

    last = (await world.deployment(deployment_id)).log[-1]
    assert last["error_code"] == "UNAUTHORIZED" and "401" in last["message"]


async def test_only_queued_deployments_run(world: World) -> None:
    deployment_id = await world.queue(await world.version())
    assert await world.run(deployment_id) == "succeeded"

    assert await world.run(deployment_id) == "skipped"
    assert await world.run(uuid.uuid4()) == "skipped"
    assert len(await _audit(world)) == 1


async def test_celery_task_runs_in_workers_own_loop(world: World) -> None:
    deployment_id = await world.queue(await world.version())
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with world.worker():
            await asyncio.to_thread(enqueue_deployment, deployment_id)
    finally:
        celery_app.conf.task_always_eager = previous

    assert (await world.deployment(deployment_id)).status == "succeeded"


class _ServicesStep:
    """模擬 #54 的「啟動程式碼服務」步驟：在 plan 加 services 段落與一筆日誌。"""

    name = "services"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    async def __call__(self, ctx: DeployContext) -> None:
        ctx.plan["services"] = [{"code": "quote_api", "status": "started"}]
        ctx.log.append({"level": "info", "event": "services_started", "message": "服務已啟動"})
        if self.fail:
            raise DeployStepError(
                "SERVICE_START_FAILED", "程式碼服務啟動失敗", [{"code": "quote_api"}]
            )


async def test_extra_steps_extend_plan_and_log(world: World) -> None:
    deployment_id = await world.queue(await world.version())
    with world.worker():
        async with open_deploy_resources() as resources:
            runner = DeploymentRunner(resources, steps=[_ServicesStep()])
            assert await runner.run(deployment_id) == "succeeded"

    deployment = await world.deployment(deployment_id)
    assert deployment.plan["services"] == [{"code": "quote_api", "status": "started"}]
    assert deployment.plan["status"] == "applied"
    assert [entry["event"] for entry in deployment.log][-2:] == ["services_started", "succeeded"]


async def test_failed_step_marks_deployment_failed_without_switching_version(world: World) -> None:
    deployment_id = await world.queue(await world.version())
    with world.worker():
        async with open_deploy_resources() as resources:
            runner = DeploymentRunner(resources, steps=[_ServicesStep(fail=True)])
            assert await runner.run(deployment_id) == "failed"

    deployment = await world.deployment(deployment_id)
    assert deployment.status == "failed"
    assert deployment.plan["services"] == [{"code": "quote_api", "status": "started"}]
    last = deployment.log[-1]
    assert last["event"] == "step_failed:services"
    assert last["error_code"] == "SERVICE_START_FAILED"
    application, versions = await world.load()
    assert application.test_version_id is None
    assert [v.status for v in versions] == ["validated"]
    assert (await _audit(world))[-1].details["error_code"] == "SERVICE_START_FAILED"
