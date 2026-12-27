"""QA 執行（P5-b1 #75）整合測試的共用輔助。

`qa_world`：建立 Project 與應用、把指定的 DSL 建成測試版本、部署到測試環境（runtime 內部介面，
真的建出 `app_<code>_test`）並記一筆成功的測試部署，api 的 `enqueue_qa_run` 換成只記錄 id。
`world.run(qa_run_id)` 在 worker 的程式碼裡執行（runtime 用 `httpx.ASGITransport`，或換成假的
`client_factory`）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import QaSettings
from app.core.permissions import GENERAL_USER
from app.models import AppVersion, QaRun, TaskEvent, TestCase, TestResult
from jb_one_worker.deploy_runtime import DeployWorkerSettings, override_deploy_runtime
from jb_one_worker.qa_runs import QaRunResult, override_qa_settings, run_qa_run
from tests.application_helpers import add_deployment, application_of, dsl_for, make_version
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, make_project, sign_in
from tests.runtime_helpers import (
    TEST_INTERNAL_SECRET,
    RuntimeDb,
    fetch_all,
    post_deploy,
    runtime_client,
)

API = "/api/v1"
ClientMaker = Callable[[], AbstractAsyncContextManager[httpx.AsyncClient]]


@dataclass
class QaWorld:
    db: RuntimeDb
    redis_url: str
    app: FastAPI
    owner: Actor
    project: dict[str, Any]
    application: dict[str, Any]
    log_root: Path
    version_id: uuid.UUID
    enqueued: list[uuid.UUID] = field(default_factory=list)

    @property
    def code(self) -> str:
        return str(self.application["code"])

    @property
    def application_id(self) -> uuid.UUID:
        return uuid.UUID(self.application["id"])

    @property
    def test_schema(self) -> str:
        return f"app_{self.code}_test"

    @property
    def qa_schema(self) -> str:
        return f"app_{self.code}_qa"

    def deploy_settings(self, secret: str = TEST_INTERNAL_SECRET) -> DeployWorkerSettings:
        return DeployWorkerSettings(
            database_url=self.db.database_url,
            redis_url=self.redis_url,
            runtime_internal_secret=SecretStr(secret),
        )

    def qa_settings(self, **overrides: Any) -> QaSettings:
        values: dict[str, Any] = {"qa_log_root": str(self.log_root)}
        values.update(overrides)
        return QaSettings(**values)

    @contextmanager
    def worker(
        self, *, client_factory: ClientMaker | None = None, **qa_overrides: Any
    ) -> Iterator[None]:
        with (
            override_deploy_runtime(
                settings=self.deploy_settings(),
                client_factory=client_factory or (lambda: runtime_client(self.db, self.redis_url)),
            ),
            override_qa_settings(self.qa_settings(**qa_overrides)),
        ):
            yield

    async def trigger(self, actor: Actor | None = None, **body: Any) -> httpx.Response:
        who = actor or self.owner
        return await who.post(f"{API}/applications/{self.application_id}/qa/runs", body)

    async def start(self, actor: Actor | None = None, **body: Any) -> uuid.UUID:
        response = await self.trigger(actor, **body)
        assert response.status_code == 202, response.text
        return uuid.UUID(response.json()["data"]["id"])

    async def run(
        self,
        qa_run_id: uuid.UUID,
        *,
        client_factory: ClientMaker | None = None,
        **qa_overrides: Any,
    ) -> QaRunResult | str:
        with self.worker(client_factory=client_factory, **qa_overrides):
            return await run_qa_run(qa_run_id)

    async def session_get(self, model: Any, ident: Any) -> Any:
        engine = create_async_engine(self.db.database_url)
        try:
            async with AsyncSession(engine) as session:
                return await session.get(model, ident)
        finally:
            await engine.dispose()

    async def qa_run(self, qa_run_id: uuid.UUID) -> QaRun:
        found: QaRun | None = await self.session_get(QaRun, qa_run_id)
        assert found is not None
        return found

    async def version(self) -> AppVersion:
        found: AppVersion | None = await self.session_get(AppVersion, self.version_id)
        assert found is not None
        return found

    async def results(self, qa_run_id: uuid.UUID) -> list[tuple[TestResult, TestCase]]:
        engine = create_async_engine(self.db.database_url)
        try:
            async with AsyncSession(engine) as session:
                rows = await session.execute(
                    select(TestResult, TestCase)
                    .join(TestCase, TestCase.id == TestResult.test_case_id)
                    .where(TestResult.qa_run_id == qa_run_id)
                    .order_by(TestResult.created_at)
                )
                return [(r, c) for r, c in rows.all()]
        finally:
            await engine.dispose()

    async def events(self) -> list[TaskEvent]:
        engine = create_async_engine(self.db.database_url)
        try:
            async with AsyncSession(engine) as session:
                rows = await session.scalars(
                    select(TaskEvent)
                    .where(
                        TaskEvent.project_id == uuid.UUID(self.project["id"]),
                        TaskEvent.event_type.like("qa.%"),
                    )
                    .order_by(TaskEvent.id)
                )
                return list(rows.all())
        finally:
            await engine.dispose()

    async def table_counts(self, schema: str) -> dict[str, int]:
        tables = await fetch_all(
            self.db.database_url,
            "SELECT tablename FROM pg_tables WHERE schemaname = $1 ORDER BY tablename",
            schema,
        )
        counts: dict[str, int] = {}
        for row in tables:
            name = row["tablename"]
            [count] = await fetch_all(
                self.db.database_url,
                f'SELECT count(*) AS n FROM "{schema}"."{name}"',  # noqa: S608 - 測試用，名稱來自 pg_tables
            )
            counts[name] = int(count["n"])
        return counts

    async def schema_exists(self, schema: str) -> bool:
        rows = await fetch_all(
            self.db.database_url, "SELECT 1 FROM pg_namespace WHERE nspname = $1", schema
        )
        return bool(rows)


@asynccontextmanager
async def qa_world(
    runtime_db: RuntimeDb,
    redis_url: str,
    make_auth_client: ClientFactory,
    tmp_path: Path,
    *,
    dsl: Callable[[str], dict[str, Any]] | None = None,
    services: dict[str, Any] | None = None,
    **settings: Any,
) -> AsyncIterator[QaWorld]:
    holder: list[FastAPI] = []
    enqueued: list[uuid.UUID] = []

    def configure(app: FastAPI) -> None:
        app.state.enqueue_qa_run = enqueued.append
        holder.append(app)

    async with make_auth_client(
        configure=configure, qa_log_root=str(tmp_path), **settings
    ) as client:
        owner = await sign_in(
            client, await create_user(runtime_db.database_url, roles=(GENERAL_USER,))
        )
        project = await make_project(owner, f"QA {uuid.uuid4().hex[:8]}")
        application = await application_of(owner, project)
        code = str(application["code"])
        version_id = await make_version(
            runtime_db.database_url,
            application,
            dsl=(dsl or dsl_for)(code),
            as_test_version=True,
        )
        if services is not None:
            await set_services(runtime_db.database_url, version_id, services)
        async with runtime_client(runtime_db, redis_url) as runtime:
            response = await post_deploy(runtime, uuid.UUID(application["id"]), version_id)
            assert response.status_code == 200, response.text
        await add_deployment(runtime_db.database_url, application, version_id, "succeeded")
        yield QaWorld(
            runtime_db,
            redis_url,
            holder[-1],
            owner,
            project,
            application,
            tmp_path,
            version_id,
            enqueued,
        )


async def set_services(database_url: str, version_id: uuid.UUID, services: dict[str, Any]) -> None:
    from sqlalchemy import update

    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(AppVersion).where(AppVersion.id == version_id).values(services=services)
            )
    finally:
        await engine.dispose()


def failed_messages(results: list[tuple[TestResult, TestCase]]) -> list[str]:
    return [f"{c.title}：{r.message}" for r, c in results if r.status in ("failed", "error")]
