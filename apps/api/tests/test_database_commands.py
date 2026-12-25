"""migration 與 seed 指令。整合測試都從全新的空資料庫開始。"""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import UNREACHABLE_DATABASE_URL, http_client, make_app

API_DIR = Path(__file__).resolve().parents[1]
PLATFORM_TABLES = {
    "organizations",
    "departments",
    "users",
    "roles",
    "permissions",
    "user_roles",
    "role_permissions",
    "projects",
}


def run_module(database_url: str, *args: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", *args],
        cwd=API_DIR,
        env={**os.environ, "DATABASE_URL": database_url},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


async def table_names(database_url: str) -> set[str]:
    engine = create_async_engine(database_url)
    async with engine.connect() as connection:
        names = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
    await engine.dispose()
    return set(names)


async def dump_tables(database_url: str) -> dict[str, list[dict[str, Any]]]:
    engine = create_async_engine(database_url)
    dump = {}
    async with engine.connect() as connection:
        for table in sorted(PLATFORM_TABLES):
            rows = await connection.execute(text(f"SELECT * FROM {table} ORDER BY 1, 2"))  # noqa: S608
            dump[table] = [dict(row) for row in rows.mappings()]
    await engine.dispose()
    return dump


def test_migration_renders_sql_without_a_database() -> None:
    sql = run_module(UNREACHABLE_DATABASE_URL, "alembic", "upgrade", "head", "--sql")

    created = set(re.findall(r"^CREATE TABLE (\w+)", sql, re.MULTILINE))
    assert created == PLATFORM_TABLES | {"alembic_version"}


@pytest.mark.integration
async def test_migration_creates_platform_tables_matching_models(database_url: str) -> None:
    run_module(database_url, "alembic", "upgrade", "head")

    assert await table_names(database_url) == PLATFORM_TABLES | {"alembic_version"}
    # model 與 migration 不一致時 alembic check 會失敗
    run_module(database_url, "alembic", "check")


@pytest.mark.integration
async def test_seed_twice_gives_identical_data(database_url: str) -> None:
    run_module(database_url, "alembic", "upgrade", "head")

    run_module(database_url, "app.commands.seed")
    first = await dump_tables(database_url)
    run_module(database_url, "app.commands.seed")

    assert await dump_tables(database_url) == first
    assert len(first["organizations"]) == 1
    assert len(first["departments"]) == 1
    assert {role["name"] for role in first["roles"]} == {
        "System Admin",
        "IT Admin",
        "Department Admin",
        "Project Owner",
        "Developer",
        "General User",
        "Auditor",
    }
    assert first["permissions"]
    assert first["users"] == []


@pytest.mark.integration
async def test_app_startup_does_not_run_migrations(database_url: str, redis_url: str) -> None:
    async with http_client(make_app(database_url, redis_url)) as client:
        assert (await client.get("/health/ready")).status_code == 200

    assert await table_names(database_url) == set()
