"""migration 0024 可升可降（P5-c #74）：資安掃描三張表、`app_versions.scan_status` 回填、
A10 已實作。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import _execute, _fetch, _ok, _tables, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

_SETUP = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig24', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig24', '測試部門' FROM org
    RETURNING id
), usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M24', 'mig24', 'mig24@example.com', id FROM dept RETURNING id, department_id
), proj AS (
    INSERT INTO projects (name, owner_id, department_id)
    SELECT 'Migration 24', id, department_id FROM usr RETURNING id, owner_id, department_id
), app AS (
    INSERT INTO applications (project_id, code, name, owner_id, department_id)
    SELECT id, 'mig24_app', 'Migration 24', owner_id, department_id FROM proj RETURNING id
)
INSERT INTO app_versions (application_id, version, dsl, dsl_version, services)
SELECT id, v.version, '{}'::jsonb, '1.0', v.services::jsonb
FROM app, (VALUES (1, '{}'), (2, '{"report_api": {"image_digest": "sha256:abc"}}'))
    AS v(version, services)
RETURNING id, application_id, version
"""
_TABLES = {"security_findings", "security_exceptions", "security_settings"}


async def test_migration_0024_backfills_scan_status_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0023"), url)
    assert not _TABLES & await _tables(url)
    await _execute(
        url,
        "INSERT INTO agents (code, name, agent_type, model_provider, model_name, token_budget, "
        "timeout_seconds, max_retries, status, implemented) VALUES "
        "('A10', 'Security Agent', 'security', 'anthropic', 'claude-sonnet-5-5', 200000, 600, 2, "
        "'disabled', false)",
    )
    versions = await _fetch(url, _SETUP)
    app_id = versions[0]["application_id"]

    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= _TABLES
    rows = await _fetch(url, "SELECT version, scan_status FROM app_versions ORDER BY version")
    # 沒有程式碼服務的版本補 not_applicable，其餘維持 not_run
    assert [(r["version"], r["scan_status"]) for r in rows] == [
        (1, "not_applicable"),
        (2, "not_run"),
    ]
    [setting] = await _fetch(url, "SELECT id, severity_threshold FROM security_settings")
    assert (setting["id"], setting["severity_threshold"]) == (1, "high")
    [a10] = await _fetch(url, "SELECT implemented, status FROM agents WHERE code = 'A10'")
    assert a10["implemented"] is True and a10["status"] == "enabled"

    # CHECK：門檻不能是 unknown、只有一列；scan_status 合法值；例外到期最晚 90 天、理由必填
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "UPDATE security_settings SET severity_threshold = 'unknown'")
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "INSERT INTO security_settings (id) VALUES (2)")
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "UPDATE app_versions SET scan_status = 'skipped'")
    insert_exception = (
        "INSERT INTO security_exceptions "  # noqa: S608
        "(application_id, tool, rule_id, reason, expires_at) "
        f"VALUES ('{app_id}', 'semgrep', 'py-eval-exec', '{{reason}}', "
        "now() + interval '{days} days')"
    )
    await _execute(url, insert_exception.format(reason="理由", days=90))
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, insert_exception.format(reason="理由", days=91))
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, insert_exception.format(reason="  ", days=10))

    _ok(alembic_args("downgrade", "0023"), url)
    assert not _TABLES & await _tables(url)
    columns = await _fetch(
        url,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'app_versions' AND column_name = 'scan_status'",
    )
    assert columns == []
    [a10] = await _fetch(url, "SELECT implemented, status FROM agents WHERE code = 'A10'")
    assert a10["implemented"] is False and a10["status"] == "disabled"

    _ok(alembic_args("upgrade", "head"), url)
