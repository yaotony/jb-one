"""Metadata Runtime（#82）整合測試的共用輔助。

- `runtime_db`（function scope）：每個測試開始前用 superuser 重設 `runtime`、`runtime_admin` 的密碼
  （角色屬於整個 cluster，`test_runtime_db_roles.py` 每次會把密碼改成隨機值），回傳兩條連線字串；
  測試結束時刪除這個測試建出來的應用 schema 與應用角色（測試 `app_<code>_test`、正式 `app_<code>`
  與 `app_<code>_owner`，P5-e1 #139）。
- `make_runtime_settings`／`make_runtime_app`／`runtime_client`：建立指向測試資料庫的 runtime app，
  用 `httpx.ASGITransport` 直接呼叫（不需要真的啟動伺服器）。
- `create_app_fixture`：用平台 API 建立 Project 與 Application（取得 `applications.code`），
  版本直接寫資料庫（`make_version`）。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.permissions import GENERAL_USER
from app.core.security import create_access_token
from jb_one_runtime.main import create_app as create_runtime_app
from jb_one_runtime.settings import RuntimeSettings
from tests.application_helpers import application_of
from tests.conftest import AccountFixture, build_settings, create_user
from tests.project_helpers import Actor, make_project, sign_in

# runtime 與 api 要用同一把金鑰簽發、驗證 access token
TEST_JWT_SECRET = "runtime-test-jwt-secret-0123456789abcdef"
TEST_INTERNAL_SECRET = "runtime-test-internal-secret-0123456789"
_DEFAULT_RUNTIME_PASSWORD = "RuntimeTestPw-0123456789"
_DEFAULT_ADMIN_PASSWORD = "RuntimeAdminTestPw-0123456789"


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def role_url(database_url: str, role: str, password: str) -> str:
    return (
        make_url(database_url)
        .set(username=role, password=password)
        .render_as_string(hide_password=False)
    )


@dataclass(frozen=True)
class RuntimeDb:
    database_url: str  # 平台資料庫（superuser，只用來準備與清理）
    runtime_url: str
    admin_url: str
    runtime_password: str
    admin_password: str


async def _app_roles(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT rolname FROM pg_roles WHERE rolname ~ '^app_[a-z0-9_]+$'")
    return {row["rolname"] for row in rows}


async def drop_app_role(conn: asyncpg.Connection, role: str) -> None:
    """刪除應用 schema（連同資料表）、角色擁有的物件與角色本身。"""
    await conn.execute(f'DROP SCHEMA IF EXISTS "{role}" CASCADE')
    await conn.execute(f'DROP OWNED BY "{role}"')
    await conn.execute(f'DROP ROLE IF EXISTS "{role}"')


@pytest.fixture
async def runtime_db(migrated_database: str) -> AsyncIterator[RuntimeDb]:
    runtime_password = os.environ.get("RUNTIME_DB_PASSWORD") or _DEFAULT_RUNTIME_PASSWORD
    admin_password = os.environ.get("RUNTIME_ADMIN_DB_PASSWORD") or _DEFAULT_ADMIN_PASSWORD
    conn = await asyncpg.connect(_plain(migrated_database))
    try:
        # 密碼只含英數與 -_，可以放進字串字面值
        await conn.execute(f"ALTER ROLE runtime PASSWORD '{runtime_password}'")
        await conn.execute(f"ALTER ROLE runtime_admin PASSWORD '{admin_password}'")
        # test_runtime_db_roles 的降級測試會收回資料庫層級的權限（角色是 cluster 共用），這裡補回
        # （與 migration 0010 相同的 GRANT，冪等）
        await conn.execute(
            "DO $$ BEGIN EXECUTE format('GRANT CONNECT ON DATABASE %I TO runtime, runtime_admin', "
            "current_database()); EXECUTE format('GRANT CREATE ON DATABASE %I TO runtime_admin', "
            "current_database()); END $$"
        )
        before = await _app_roles(conn)
    finally:
        await conn.close()
    try:
        yield RuntimeDb(
            database_url=migrated_database,
            runtime_url=role_url(migrated_database, "runtime", runtime_password),
            admin_url=role_url(migrated_database, "runtime_admin", admin_password),
            runtime_password=runtime_password,
            admin_password=admin_password,
        )
    finally:
        conn = await asyncpg.connect(_plain(migrated_database))
        try:
            for role in sorted(await _app_roles(conn) - before):
                await drop_app_role(conn, role)
        finally:
            await conn.close()


def fresh_app_code() -> str:
    """符合 `^[a-z][a-z0-9_]{1,39}$` 的隨機應用代碼。"""
    return f"rt{uuid.uuid4().hex[:12]}"


def make_runtime_settings(db: RuntimeDb, redis_url: str, **overrides: object) -> RuntimeSettings:
    values: dict[str, object] = {
        "runtime_database_url": db.runtime_url,
        "runtime_admin_database_url": db.admin_url,
        "redis_url": redis_url,
        "app_env": "test",
        "app_version": "9.9.9-test",
        "health_check_timeout_seconds": 3.0,
        "jwt_secret": TEST_JWT_SECRET,
        "runtime_internal_secret": TEST_INTERNAL_SECRET,
        "runtime_deploy_statement_timeout_seconds": 30,
        "runtime_database_pool_size": 3,
        "runtime_database_max_overflow": 2,
    }
    values.update(overrides)
    return RuntimeSettings.model_validate(values)


def make_runtime_app(db: RuntimeDb, redis_url: str, **overrides: object) -> FastAPI:
    return create_runtime_app(make_runtime_settings(db, redis_url, **overrides))


async def dispose_runtime_app(app: FastAPI) -> None:
    await app.state.redis.aclose()
    await app.state.runtime_engine.dispose()
    await app.state.admin_engine.dispose()


@asynccontextmanager
async def runtime_client(
    db: RuntimeDb, redis_url: str, *, lifespan: bool = False, **overrides: object
) -> AsyncIterator[httpx.AsyncClient]:
    """指向測試資料庫的 runtime app 的 HTTP client；`lifespan=True` 時啟動 Redis 失效訂閱。"""
    app = make_runtime_app(db, redis_url, **overrides)
    try:
        if lifespan:
            async with app.router.lifespan_context(app), _client(app) as client:
                yield client
        else:
            async with _client(app) as client:
                yield client
    finally:
        await dispose_runtime_app(app)


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        yield client


def internal_headers(secret: str = TEST_INTERNAL_SECRET) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def user_token(user_id: uuid.UUID, *, secret: str = TEST_JWT_SECRET) -> dict[str, str]:
    """用 api 的簽發函式產生使用者的 access token header（runtime 只驗證它）。"""
    settings: Settings = build_settings(jwt_secret=secret)
    token = create_access_token(settings, user_id=user_id, roles=[GENERAL_USER])
    return {"Authorization": f"Bearer {token.token}"}


@dataclass
class AppFixture:
    owner: Actor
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
    def production_schema(self) -> str:
        return f"app_{self.code}"


async def create_app_fixture(
    client: httpx.AsyncClient, database_url: str, *, user: AccountFixture | None = None
) -> AppFixture:
    """用平台 API 建立 Project（同時建立 Application）；建立者是 Project owner。"""
    account = user or await create_user(database_url, roles=(GENERAL_USER,))
    owner = await sign_in(client, account)
    project = await make_project(owner, f"執行測試 {uuid.uuid4().hex[:8]}")
    return AppFixture(owner, project, await application_of(owner, project))


async def fetch_all(url: str, query: str, *args: object) -> list[asyncpg.Record]:
    """用 superuser 查資料（驗證用）。"""
    conn = await asyncpg.connect(_plain(url))
    try:
        return list(await conn.fetch(query, *args))
    finally:
        await conn.close()


async def execute(url: str, query: str, *args: object) -> None:
    conn = await asyncpg.connect(_plain(url))
    try:
        await conn.execute(query, *args)
    finally:
        await conn.close()


async def post_deploy(
    client: httpx.AsyncClient,
    application_id: uuid.UUID,
    version_id: uuid.UUID,
    *,
    dry_run: bool = False,
    deployment_id: uuid.UUID | None = None,
    environment: str | None = None,
) -> httpx.Response:
    """呼叫 runtime 內部介面部署一個版本（回傳原始回應，由測試決定怎麼斷言）。"""
    body: dict[str, Any] = {
        "application_id": str(application_id),
        "app_version_id": str(version_id),
        "dry_run": dry_run,
    }
    if environment is not None:
        body["environment"] = environment
    if deployment_id is not None:
        body["deployment_id"] = str(deployment_id)
    return await client.post("/runtime/internal/deployments", headers=internal_headers(), json=body)


async def deploy_example(
    client: httpx.AsyncClient, db: RuntimeDb, app: AppFixture, dsl: dict[str, Any] | None = None
) -> uuid.UUID:
    """把範例 DSL（或指定的 DSL）建成版本並部署；回傳版本 id。"""
    from tests.application_helpers import dsl_for, make_version

    version_id = await make_version(
        db.database_url, app.application, dsl=dsl if dsl is not None else dsl_for(app.code)
    )
    response = await post_deploy(client, app.application_id, version_id)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "applied", response.text
    return version_id
