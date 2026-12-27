"""migration 0027 可升可降（P5-b1 #75）：`qa_runs`（同一應用只有一筆進行中）、`test_cases`
（同一版 fingerprint 唯一）、`test_results`（同一次執行每個案例一筆）、A09 改為已實作。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import _execute, _fetch, _ok, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

_SETUP = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig27', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig27', '測試部門' FROM org
    RETURNING id
), usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M27', 'mig27', 'mig27@example.com', id FROM dept RETURNING id, department_id
), proj AS (
    INSERT INTO projects (name, owner_id, department_id)
    SELECT 'Migration 27', id, department_id FROM usr RETURNING id, owner_id, department_id
), app AS (
    INSERT INTO applications (project_id, code, name, owner_id, department_id)
    SELECT id, 'mig27_app', 'Migration 27', owner_id, department_id FROM proj RETURNING id
)
INSERT INTO app_versions (application_id, version, dsl, dsl_version)
SELECT app.id, 1, '{}'::jsonb, '1.0' FROM app
RETURNING id, application_id
"""


async def test_migration_0027_constraints_and_downgrade(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0026"), url)
    await _execute(
        url,
        "INSERT INTO agents (code, name, agent_type, model_provider, model_name, token_budget, "
        "timeout_seconds, max_retries, status, implemented) VALUES "
        "('A09', 'QA Agent', 'qa', 'anthropic', 'claude-sonnet-5-5', 200000, 600, 2, "
        "'disabled', false)",
    )
    [version] = await _fetch(url, _SETUP)
    version_id, app_id = version["id"], version["application_id"]

    _ok(alembic_args("upgrade", "0027"), url)
    [a09] = await _fetch(url, "SELECT implemented, status FROM agents WHERE code = 'A09'")
    assert a09["implemented"] is True and a09["status"] == "enabled"

    run = (
        "INSERT INTO qa_runs (application_id, app_version_id, status, triggered_by) "  # noqa: S608
        f"VALUES ('{app_id}', '{version_id}', '{{status}}', 'user') RETURNING id"
    )
    [first] = await _fetch(url, run.format(status="queued"))
    # 同一個應用只能有一筆進行中（queued／running）
    for status in ("queued", "running"):
        with pytest.raises(asyncpg.UniqueViolationError):
            await _fetch(url, run.format(status=status))
    for status in ("passed", "failed", "cancelled", "error"):
        await _fetch(url, run.format(status=status))
    with pytest.raises(asyncpg.CheckViolationError):
        await _fetch(url, run.format(status="unknown"))
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "UPDATE qa_runs SET triggered_by = 'robot'")
    [summary] = await _fetch(url, f"SELECT summary FROM qa_runs WHERE id = '{first['id']}'")  # noqa: S608
    assert summary["summary"] == "{}"

    case = (
        "INSERT INTO test_cases (application_id, app_version_id, type, title, fingerprint) "  # noqa: S608
        f"VALUES ('{app_id}', '{version_id}', '{{type}}', '案例', '{{fp}}') RETURNING id"
    )
    [tc] = await _fetch(url, case.format(type="api", fp="a" * 64))
    with pytest.raises(asyncpg.UniqueViolationError):
        await _fetch(url, case.format(type="permission", fp="a" * 64))
    with pytest.raises(asyncpg.CheckViolationError):
        await _fetch(url, case.format(type="smoke", fp="b" * 64))
    [source] = await _fetch(url, f"SELECT source FROM test_cases WHERE id = '{tc['id']}'")  # noqa: S608
    assert source["source"] == "platform"

    result = (
        "INSERT INTO test_results (qa_run_id, test_case_id, status) "  # noqa: S608
        f"VALUES ('{first['id']}', '{tc['id']}', '{{status}}')"
    )
    await _execute(url, result.format(status="passed"))
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(url, result.format(status="failed"))
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            "INSERT INTO test_results (qa_run_id, test_case_id, status) "  # noqa: S608
            f"SELECT id, '{tc['id']}', 'unknown' FROM qa_runs WHERE status = 'passed'",
        )
    # 應用刪除：執行、案例、結果一起刪
    await _execute(url, f"DELETE FROM app_versions WHERE id = '{version_id}'")  # noqa: S608
    for table in ("qa_runs", "test_cases", "test_results"):
        assert await _fetch(url, f"SELECT 1 FROM {table}") == []  # noqa: S608

    _ok(alembic_args("downgrade", "0026"), url)
    tables = await _fetch(
        url,
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_name IN ('qa_runs', 'test_cases', 'test_results')",
    )
    assert tables == []
    [a09] = await _fetch(url, "SELECT implemented, status FROM agents WHERE code = 'A09'")
    assert a09["implemented"] is False and a09["status"] == "disabled"
    _ok(alembic_args("upgrade", "head"), url)
