"""migration 0007 可升可降：project_context、specifications 的 superseded 與確認欄位。"""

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
    INSERT INTO organizations (code, name) VALUES ('mig7', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig7', '測試部門' FROM org
    RETURNING id
), owner AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M7', 'mig7', 'mig7@example.com', id FROM dept RETURNING id, department_id
)
INSERT INTO projects (name, owner_id, department_id)
SELECT '測試專案', id, department_id FROM owner RETURNING id
"""


async def _columns(url: str, table: str) -> set[str]:
    rows = await _fetch(
        url,
        f"SELECT column_name FROM information_schema.columns WHERE table_name = '{table}'",  # noqa: S608 - table 由測試程式固定
    )
    return {row["column_name"] for row in rows}


async def _spec(url: str, project_id: str, version: int, status: str) -> None:
    await _execute(
        url,
        "INSERT INTO specifications (project_id, document_type, content, version, status) "  # noqa: S608
        f"VALUES ('{project_id}', 'prd', 'x', {version}, '{status}')",
    )


async def test_migration_0007_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0006"), url)
    assert "project_context" not in await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
    assert "project_context" in await _tables(url)
    assert {"project_id", "summary", "token_estimate", "source_task_id", "updated_at"} <= (
        await _columns(url, "project_context")
    )
    assert {"supersedes_id", "confirmed_at", "confirmed_by"} <= await _columns(
        url, "specifications"
    )

    [project] = await _fetch(url, _PROJECT)
    project_id = str(project["id"])
    await _spec(url, project_id, 1, "superseded")
    await _spec(url, project_id, 2, "confirmed")
    # 同專案同類型只能有一份 confirmed
    with pytest.raises(asyncpg.UniqueViolationError):
        await _spec(url, project_id, 3, "confirmed")
    await _execute(
        url,
        f"INSERT INTO project_context (project_id, summary) VALUES ('{project_id}', 's')",  # noqa: S608
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            f"INSERT INTO project_context (project_id, summary) VALUES ('{project_id}', 't')",  # noqa: S608
        )

    _ok(alembic_args("downgrade", "0006"), url)
    assert "project_context" not in await _tables(url)
    assert "supersedes_id" not in await _columns(url, "specifications")
    statuses = [r["status"] for r in await _fetch(url, "SELECT status FROM specifications")]
    assert sorted(statuses) == ["confirmed", "draft"]
    with pytest.raises(asyncpg.CheckViolationError):
        await _spec(url, project_id, 4, "superseded")
    _ok(alembic_args("upgrade", "head"), url)
