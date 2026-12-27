"""重設測試資料（#82）：`POST /applications/{id}/test-data/reset`。

api 經 `app.state.runtime_transport`（`httpx.ASGITransport`）呼叫 runtime app 的內部介面，
runtime 連同一個測試資料庫。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.core.permissions import GENERAL_USER, IT_ADMIN
from tests.application_helpers import application_of, dsl_for, make_version
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, add_member, make_project, sign_in
from tests.runtime_helpers import (
    TEST_INTERNAL_SECRET,
    RuntimeDb,
    dispose_runtime_app,
    execute,
    fetch_all,
    make_runtime_app,
    post_deploy,
    runtime_client,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

API = "/api/v1"


@dataclass
class World:
    db: RuntimeDb
    api: FastAPI
    owner: Actor
    member: Actor
    outsider: Actor
    it_admin: Actor
    project: dict[str, Any]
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

    @property
    def path(self) -> str:
        return f"{API}/applications/{self.application_id}/test-data/reset"

    async def reset(self, actor: Actor, confirm_code: str | None = None) -> Any:
        return await actor.post(self.path, {"confirm_code": confirm_code or self.code})

    async def deploy(self, redis_url: str) -> None:
        version_id = await make_version(
            self.db.database_url,
            self.application,
            dsl=dsl_for(self.code),
            as_test_version=True,
        )
        async with runtime_client(self.db, redis_url) as client:
            response = await post_deploy(client, self.application_id, version_id)
        assert response.json()["data"]["status"] == "applied", response.text

    async def count(self, table: str) -> int:
        [row] = await fetch_all(
            self.db.database_url,
            f'SELECT count(*) AS n FROM "{self.schema}"."{table}"',  # noqa: S608
        )
        return int(row["n"])


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[World]:
    runtime_app = make_runtime_app(runtime_db, redis_url)
    holder: list[FastAPI] = []

    def configure(app: FastAPI) -> None:
        app.state.runtime_transport = httpx.ASGITransport(app=runtime_app)
        holder.append(app)

    db = runtime_db.database_url
    try:
        async with make_auth_client(
            configure=configure, runtime_internal_secret=TEST_INTERNAL_SECRET
        ) as client:
            owner = await sign_in(client, await create_user(db, roles=(GENERAL_USER,)))
            member = await sign_in(client, await create_user(db, roles=(GENERAL_USER,)))
            outsider = await sign_in(client, await create_user(db, roles=(GENERAL_USER,)))
            it_admin = await sign_in(client, await create_user(db, roles=(IT_ADMIN,)))
            project = await make_project(owner, "重設測試資料")
            assert (await add_member(owner, project["id"], member.account)).status_code == 201
            application = await application_of(owner, project)
            yield World(
                runtime_db, holder[-1], owner, member, outsider, it_admin, project, application
            )
    finally:
        await dispose_runtime_app(runtime_app)


async def test_reset_clears_data_keeps_tables_and_writes_audit(
    world: World, redis_url: str
) -> None:
    await world.deploy(redis_url)
    await execute(
        world.db.database_url,
        f'INSERT INTO "{world.schema}".work_request (created_by, title) '  # noqa: S608
        "SELECT gen_random_uuid(), 'r' || g FROM generate_series(1, 3) g",
    )
    await execute(
        world.db.database_url,
        f'INSERT INTO "{world.schema}".outbox (event_type, payload) '  # noqa: S608
        "VALUES ('x', '{}'), ('y', '{}')",
    )
    tables_before = await fetch_all(
        world.db.database_url,
        "SELECT tablename FROM pg_tables WHERE schemaname = $1 ORDER BY 1",
        world.schema,
    )

    response = await world.reset(world.owner)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    by_name = {t["name"]: t["rows_deleted"] for t in data["tables"]}
    assert by_name["work_request"] == 3 and by_name["outbox"] == 2
    assert "schema_meta" not in by_name
    assert data["rows_deleted_total"] == 5 and data["reset_at"]
    assert await world.count("work_request") == 0 and await world.count("outbox") == 0
    # 資料表與 schema_meta 都還在
    assert tables_before == await fetch_all(
        world.db.database_url,
        "SELECT tablename FROM pg_tables WHERE schemaname = $1 ORDER BY 1",
        world.schema,
    )
    assert await world.count("schema_meta") == 1

    [row] = [
        r
        for r in await audit_rows(world.db.database_url, action="application.test_data_reset")
        if r.resource_id == str(world.application_id)
    ]
    assert row.user_id == world.owner.id
    assert row.details["result"] == "succeeded" and row.details["code"] == world.code
    assert row.details["rows_deleted_total"] == 5
    assert {t["name"] for t in row.details["tables"]} >= {"work_request", "outbox"}
    assert row.details["test_version_id"]
    assert (await world.reset(world.it_admin)).status_code == 200  # applications.manage


async def test_permissions_and_confirmation(world: World, redis_url: str) -> None:
    await world.deploy(redis_url)

    assert (await world.reset(world.member)).status_code == 403
    assert (await world.reset(world.outsider)).status_code == 404
    wrong = await world.reset(world.owner, "not-the-code")
    assert wrong.status_code == 422
    assert wrong.json()["error"]["details"] == [
        {"field": "confirm_code", "message": "請輸入應用代碼確認"}
    ]
    assert (await world.owner.post(world.path, {})).status_code == 422
    rows = await audit_rows(world.db.database_url, action="application.test_data_reset")
    assert [r for r in rows if r.resource_id == str(world.application_id)] == []


async def test_not_deployed_and_deployment_in_progress_conflict(
    world: World, redis_url: str
) -> None:
    not_deployed = await world.reset(world.owner)
    assert not_deployed.status_code == 409
    assert not_deployed.json()["error"]["code"] == "APP_NOT_DEPLOYED"

    await world.deploy(redis_url)
    await execute(
        world.db.database_url,
        "INSERT INTO deployments "
        "(application_id, app_version_id, environment, status, triggered_by) "
        "SELECT $1, test_version_id, 'test', 'running', 'user' FROM applications WHERE id = $1",
        world.application_id,
    )
    busy = await world.reset(world.owner)
    assert busy.status_code == 409
    assert busy.json()["error"]["code"] == "DEPLOYMENT_IN_PROGRESS"


async def test_runtime_secret_not_configured_is_503(
    runtime_db: RuntimeDb, make_auth_client: ClientFactory, redis_url: str
) -> None:
    db = runtime_db.database_url
    async with make_auth_client() as client:  # 沒有設定 RUNTIME_INTERNAL_SECRET
        owner = await sign_in(client, await create_user(db, roles=(GENERAL_USER,)))
        project = await make_project(owner, "未設定密鑰")
        application = await application_of(owner, project)
        await make_version(db, application, dsl=dsl_for(application["code"]), as_test_version=True)

        response = await owner.post(
            f"{API}/applications/{application['id']}/test-data/reset",
            {"confirm_code": application["code"]},
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "RUNTIME_NOT_CONFIGURED"


async def test_runtime_failure_is_503_and_audited(world: World, redis_url: str) -> None:
    await world.deploy(redis_url)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    world.api.state.runtime_transport = httpx.MockTransport(refuse)
    response = await world.reset(world.owner)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "RUNTIME_UNAVAILABLE"
    [row] = [
        r
        for r in await audit_rows(world.db.database_url, action="application.test_data_reset")
        if r.resource_id == str(world.application_id)
    ]
    assert row.details["result"] == "failed" and row.details["error_code"] == "RUNTIME_UNAVAILABLE"
    assert row.details["rows_deleted_total"] == 0

    # runtime 回錯誤碼（例如密鑰不符）也是 503，稽核記 runtime 的錯誤碼
    def reject(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"success": False, "error": {"code": "UNAUTHORIZED", "message": "x"}}
        )

    world.api.state.runtime_transport = httpx.MockTransport(reject)
    assert (await world.reset(world.owner)).status_code == 503
    rows = [
        r
        for r in await audit_rows(world.db.database_url, action="application.test_data_reset")
        if r.resource_id == str(world.application_id)
    ]
    assert rows[-1].details["error_code"] == "UNAUTHORIZED"
