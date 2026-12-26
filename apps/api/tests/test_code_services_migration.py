"""migration 0011 可升可降（P4-c #51）。

code_services、code_service_builds，以及 task_events.task_id 改為可空。
"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import _execute, _fetch, _ok, _tables, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

NEW_TABLES = {"code_services", "code_service_builds"}

_SETUP = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig11', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig11', '測試部門' FROM org
    RETURNING id
), usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M11', 'mig11', 'mig11@example.com', id FROM dept RETURNING id, department_id
), proj AS (
    INSERT INTO projects (name, owner_id, department_id)
    SELECT 'Migration 11', id, department_id FROM usr RETURNING id, owner_id, department_id
)
INSERT INTO applications (project_id, code, name, owner_id, department_id)
SELECT id, 'mig11_app', 'Migration 11', owner_id, department_id FROM proj
RETURNING id, project_id
"""


async def _nullable(url: str, table: str, column: str) -> bool:
    [row] = await _fetch(
        url,
        "SELECT is_nullable FROM information_schema.columns "  # noqa: S608 - 值由測試程式固定
        f"WHERE table_name = '{table}' AND column_name = '{column}'",
    )
    return bool(row["is_nullable"] == "YES")


async def test_migration_0011_upgrades_constraints_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0009"), url)
    assert not NEW_TABLES & await _tables(url)
    assert not await _nullable(url, "task_events", "task_id")
    [app] = await _fetch(url, _SETUP)

    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= NEW_TABLES
    assert await _nullable(url, "task_events", "task_id")

    [service] = await _fetch(
        url,
        "INSERT INTO code_services (application_id, name, kind, purpose) "  # noqa: S608
        f"VALUES ('{app['id']}', 'report_api', 'api', '工時統計') RETURNING id, status",
    )
    assert service["status"] == "active"
    [build] = await _fetch(
        url,
        "INSERT INTO code_service_builds (service_id, trigger, git_branch, git_commit) "  # noqa: S608
        f"VALUES ('{service['id']}', 'manual', 'feature/x', 'abc123') "
        "RETURNING id, status, attempt, checks",
    )
    assert (build["status"], build["attempt"], build["checks"]) == ("queued", 1, "[]")
    await _execute(
        url,
        f"UPDATE code_services SET current_build_id = '{build['id']}' "  # noqa: S608
        f"WHERE id = '{service['id']}'",
    )
    # 名稱唯一（同一應用）、名稱格式、種類、觸發來源、狀態都有限制
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            "INSERT INTO code_services (application_id, name, kind) "  # noqa: S608
            f"VALUES ('{app['id']}', 'report_api', 'page')",
        )
    for bad in ("('Bad-Name', 'api')", "('ok_name', 'worker')"):
        with pytest.raises(asyncpg.CheckViolationError):
            await _execute(
                url,
                "INSERT INTO code_services (application_id, name, kind) "  # noqa: S608
                f"VALUES ('{app['id']}', {bad.strip('()')})",
            )
    for column, value in (("trigger", "cron"), ("status", "merged"), ("attempt", "0")):
        with pytest.raises(asyncpg.CheckViolationError):
            await _execute(
                url,
                f"UPDATE code_service_builds SET {column} = '{value}' "  # noqa: S608
                f"WHERE id = '{build['id']}'",
            )
    # 建置事件不屬於任何 AI 任務
    await _execute(
        url,
        "INSERT INTO task_events (task_id, project_id, event_type, payload) "  # noqa: S608
        f"VALUES (NULL, '{app['project_id']}', 'build.started', '{{}}')",
    )

    _ok(alembic_args("downgrade", "0009"), url)
    assert not NEW_TABLES & await _tables(url)
    assert not await _nullable(url, "task_events", "task_id")
    assert await _fetch(url, "SELECT id FROM task_events WHERE event_type = 'build.started'") == []

    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= NEW_TABLES
