"""migration 0009 可升可降：external_connections、external_connection_projects。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import (
    _execute,
    _fetch,
    _ok,
    _tables,
    scratch_database,
)

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

_PROJECT = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig9', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig9', '測試部門' FROM org
    RETURNING id
), owner AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M9', 'mig9', 'mig9@example.com', id FROM dept RETURNING id, department_id
)
INSERT INTO projects (name, owner_id, department_id)
SELECT '測試專案', id, department_id FROM owner RETURNING id
"""

_TABLES = {"external_connections", "external_connection_projects"}


async def _columns(url: str, table: str) -> set[str]:
    rows = await _fetch(
        url,
        f"SELECT column_name FROM information_schema.columns WHERE table_name = '{table}'",  # noqa: S608 - table 由測試程式固定
    )
    return {row["column_name"] for row in rows}


async def _connection(url: str, name: str, type_: str = "http", status: str = "active") -> None:
    await _execute(
        url,
        "INSERT INTO external_connections (name, type, status) "  # noqa: S608
        f"VALUES ('{name}', '{type_}', '{status}')",
    )


async def test_migration_0009_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0008"), url)
    assert not _TABLES & await _tables(url)

    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= _TABLES
    assert {
        "id",
        "name",
        "type",
        "config",
        "encrypted_credentials",
        "credential_hint",
        "status",
        "last_tested_at",
        "last_test_ok",
        "last_test_message",
        "created_by",
        "updated_by",
        "created_at",
        "updated_at",
    } <= await _columns(url, "external_connections")
    assert {"connection_id", "project_id", "created_at"} <= await _columns(
        url, "external_connection_projects"
    )

    # 預設值
    await _connection(url, "ERP")
    [row] = await _fetch(url, "SELECT status, config::text AS config FROM external_connections")
    assert (row["status"], row["config"]) == ("active", "{}")

    # CHECK：type、status
    with pytest.raises(asyncpg.CheckViolationError):
        await _connection(url, "bad-type", type_="ftp")
    with pytest.raises(asyncpg.CheckViolationError):
        await _connection(url, "bad-status", status="archived")
    # lower(name) 唯一
    with pytest.raises(asyncpg.UniqueViolationError):
        await _connection(url, "erp")

    # 刪除 Project 時關聯 CASCADE；刪除連線時關聯 CASCADE
    [project] = await _fetch(url, _PROJECT)
    project_id = str(project["id"])
    await _connection(url, "Teams", type_="teams_webhook")
    for name in ("ERP", "Teams"):
        await _execute(
            url,
            "INSERT INTO external_connection_projects (connection_id, project_id) "  # noqa: S608
            f"SELECT id, '{project_id}' FROM external_connections WHERE name = '{name}'",
        )
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            "INSERT INTO external_connection_projects (connection_id, project_id) "  # noqa: S608
            f"SELECT id, '{project_id}' FROM external_connections WHERE name = 'ERP'",
        )
    await _execute(url, "DELETE FROM external_connections WHERE name = 'Teams'")
    assert len(await _fetch(url, "SELECT 1 FROM external_connection_projects")) == 1
    await _execute(url, f"DELETE FROM projects WHERE id = '{project_id}'")  # noqa: S608
    assert await _fetch(url, "SELECT 1 FROM external_connection_projects") == []
    assert len(await _fetch(url, "SELECT 1 FROM external_connections")) == 1

    _ok(alembic_args("downgrade", "0008"), url)
    assert not _TABLES & await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= _TABLES
