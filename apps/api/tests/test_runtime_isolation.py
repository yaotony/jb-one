"""應用資料的隔離（#82）：只有進入應用角色才碰得到應用 schema。

- 非 superuser 的探測角色（模擬 api 之後的受限帳號）讀不到應用表；
  api 目前連線用的是 superuser（見 docs/SECURITY.md 的限制），所以用替代驗收。
- `public` 對應用 schema 沒有 USAGE；`runtime` 沒有 `SET ROLE` 就讀不到。
- `app_role_connection` 裡可以讀寫；丟例外後同一條連線還回連線池時已經回到 `runtime`。
- 平台帳號在 `pg_auth_members` 沒有應用角色的成員資格。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import asyncpg
import pytest
from sqlalchemy import text

from jb_one_runtime.db import AppTarget, app_role_connection, create_runtime_engine
from tests.conftest import ClientFactory
from tests.runtime_helpers import (
    AppFixture,
    RuntimeDb,
    create_app_fixture,
    deploy_example,
    execute,
    fetch_all,
    role_url,
    runtime_client,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


@dataclass
class World:
    db: RuntimeDb
    app: AppFixture


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[World]:
    async with make_auth_client() as api_client:
        app = await create_app_fixture(api_client, runtime_db.database_url)
    async with runtime_client(runtime_db, redis_url) as client:
        await deploy_example(client, runtime_db, app)
    yield World(runtime_db, app)


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def test_restricted_platform_style_role_cannot_read_application_tables(world: World) -> None:
    probe = f"rt_probe_{uuid.uuid4().hex[:10]}"
    password = f"Probe-{uuid.uuid4().hex}"
    await execute(world.db.database_url, f"CREATE ROLE {probe} LOGIN PASSWORD '{password}'")
    try:
        conn = await asyncpg.connect(_plain(role_url(world.db.database_url, probe, password)))
        try:
            for table in ("work_request", "schema_meta", "outbox"):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.fetch(f'SELECT * FROM "{world.app.schema}"."{table}"')  # noqa: S608
            # 也不能 SET ROLE 成應用角色
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(f'SET ROLE "{world.app.schema}"')
        finally:
            await conn.close()
    finally:
        await execute(world.db.database_url, f"DROP ROLE IF EXISTS {probe}")


async def test_public_has_no_usage_on_application_schema(world: World) -> None:
    [row] = await fetch_all(
        world.db.database_url,
        "SELECT has_schema_privilege('public', $1, 'USAGE') AS usage",
        world.app.schema,
    )
    assert row["usage"] is False


async def test_runtime_without_set_role_cannot_read_application_tables(world: World) -> None:
    conn = await asyncpg.connect(_plain(world.db.runtime_url))
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch(f'SELECT * FROM "{world.app.schema}".work_request')  # noqa: S608
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch(f'SELECT * FROM "{world.app.schema}".schema_meta')  # noqa: S608
    finally:
        await conn.close()


async def test_app_role_connection_can_read_and_write(world: World) -> None:
    engine = create_runtime_engine(
        world.db.runtime_url, connect_timeout=3, pool_size=2, max_overflow=0
    )
    try:
        async with app_role_connection(engine, AppTarget(world.app.code)) as conn:
            assert await conn.scalar(text("SELECT current_user")) == world.app.schema
            await conn.execute(
                text("INSERT INTO work_request (created_by, title) VALUES (gen_random_uuid(), 'x')")
            )
        async with app_role_connection(engine, AppTarget(world.app.code)) as conn:
            assert await conn.scalar(text("SELECT count(*) FROM work_request")) == 1
            assert await conn.scalar(text("SELECT count(*) FROM schema_meta")) == 1
    finally:
        await engine.dispose()


async def test_role_is_reset_after_exception_on_same_pooled_connection(world: World) -> None:
    # 只有一條連線：例外之後拿到的一定是同一條
    engine = create_runtime_engine(
        world.db.runtime_url, connect_timeout=3, pool_size=1, max_overflow=0
    )
    try:
        with pytest.raises(RuntimeError, match="boom"):
            async with app_role_connection(engine, AppTarget(world.app.code)) as conn:
                assert await conn.scalar(text("SELECT current_user")) == world.app.schema
                raise RuntimeError("boom")
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT current_user")) == "runtime"

        # 交易中 SQL 失敗（交易進入 aborted 狀態）也一樣
        with pytest.raises(Exception, match="does_not_exist"):
            async with app_role_connection(engine, AppTarget(world.app.code)) as conn:
                await conn.execute(text("SELECT * FROM does_not_exist"))
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT current_user")) == "runtime"
            # runtime 仍然讀不到應用表
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute(text(f'SELECT 1 FROM "{world.app.schema}".work_request'))  # noqa: S608
    finally:
        await engine.dispose()


async def test_platform_account_is_not_a_member_of_application_role(world: World) -> None:
    [row] = await fetch_all(
        world.db.database_url,
        "SELECT count(*) AS n FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
        "WHERE r.rolname = $1 "
        "AND m.member = (SELECT oid FROM pg_roles WHERE rolname = current_user)",
        world.app.schema,
    )
    assert row["n"] == 0
    members = await fetch_all(
        world.db.database_url,
        "SELECT m2.rolname AS member FROM pg_auth_members m "
        "JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles m2 ON m2.oid = m.member "
        "WHERE r.rolname = $1",
        world.app.schema,
    )
    assert {row["member"] for row in members} == {"runtime", "runtime_admin"}
