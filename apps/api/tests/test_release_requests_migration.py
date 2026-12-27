"""migration 0026 可升可降（P5-e2 #77）：`release_requests`（同一應用只有一筆進行中）、
`release_approvals`（每階段一筆、auto 只在 owner 階段）、`app_versions.change_class`、
`deployments.release_request_id` 的 FK、A11 改為已實作。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import _execute, _fetch, _ok, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

_SETUP = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig26', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig26', '測試部門' FROM org
    RETURNING id
), usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M26', 'mig26', 'mig26@example.com', id FROM dept RETURNING id, department_id
), proj AS (
    INSERT INTO projects (name, owner_id, department_id)
    SELECT 'Migration 26', id, department_id FROM usr RETURNING id, owner_id, department_id
), app AS (
    INSERT INTO applications (project_id, code, name, owner_id, department_id)
    SELECT id, 'mig26_app', 'Migration 26', owner_id, department_id FROM proj RETURNING id, owner_id
)
INSERT INTO app_versions (application_id, version, dsl, dsl_version)
SELECT app.id, 1, '{}'::jsonb, '1.0' FROM app
RETURNING id, application_id
"""


async def test_migration_0026_constraints_and_downgrade(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0025"), url)
    [version] = await _fetch(url, _SETUP)
    version_id, app_id = version["id"], version["application_id"]
    [owner] = await _fetch(url, "SELECT owner_id FROM applications")
    user = owner["owner_id"]
    # P5-e1 時期留下、對不到任何申請的 release_request_id
    await _execute(
        url,
        "INSERT INTO deployments (application_id, app_version_id, environment, status, "  # noqa: S608
        f"triggered_by, release_request_id) VALUES ('{app_id}', '{version_id}', 'production', "
        "'succeeded', 'release', gen_random_uuid())",
    )
    await _execute(
        url,
        "INSERT INTO agents (code, name, agent_type, model_provider, model_name, token_budget, "
        "timeout_seconds, max_retries, status, implemented) VALUES "
        "('A09', 'QA Agent', 'qa', 'anthropic', 'claude-sonnet-5-5', 200000, 600, 2, "
        "'disabled', false), "
        "('A11', 'DevOps Agent', 'devops', 'anthropic', 'claude-sonnet-5-5', 200000, 600, 2, "
        "'disabled', false)",
    )

    _ok(alembic_args("upgrade", "0026"), url)
    [deployment] = await _fetch(url, "SELECT release_request_id FROM deployments")
    assert deployment["release_request_id"] is None
    [a11] = await _fetch(url, "SELECT implemented, status FROM agents WHERE code = 'A11'")
    assert a11["implemented"] is True and a11["status"] == "enabled"
    [a09] = await _fetch(url, "SELECT implemented FROM agents WHERE code = 'A09'")
    assert a09["implemented"] is False

    insert = (
        "INSERT INTO release_requests (application_id, app_version_id, change_class, status, "  # noqa: S608
        f"requested_by) VALUES ('{app_id}', '{version_id}', 'dsl_only', '{{status}}', '{user}') "
        "RETURNING id"
    )
    [first] = await _fetch(url, insert.format(status="pending"))
    # 同一個應用只能有一筆進行中（pending／owner_approved／approved／deploying）
    for status in ("pending", "owner_approved", "approved", "deploying"):
        with pytest.raises(asyncpg.UniqueViolationError):
            await _fetch(url, insert.format(status=status))
    # 已結束的不受限制
    for status in ("deployed", "failed", "rejected", "cancelled", "rolled_back"):
        await _fetch(url, insert.format(status=status))
    with pytest.raises(asyncpg.CheckViolationError):
        await _fetch(url, insert.format(status="unknown"))

    approval = (
        "INSERT INTO release_approvals (release_request_id, stage, approver_id, decision, auto) "  # noqa: S608
        f"VALUES ('{first['id']}', '{{stage}}', '{user}', 'approved', {{auto}})"
    )
    await _execute(url, approval.format(stage="owner", auto="true"))
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(url, approval.format(stage="owner", auto="false"))
    with pytest.raises(asyncpg.CheckViolationError):  # auto 只在 owner 階段
        await _execute(url, approval.format(stage="it_admin", auto="true"))
    await _execute(url, approval.format(stage="it_admin", auto="false"))

    # app_versions.change_class
    await _execute(url, f"UPDATE app_versions SET change_class = 'code' WHERE id = '{version_id}'")  # noqa: S608
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, "UPDATE app_versions SET change_class = 'other'")
    # deployments.release_request_id 的 FK（SET NULL）
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await _execute(url, "UPDATE deployments SET release_request_id = gen_random_uuid()")
    await _execute(url, f"UPDATE deployments SET release_request_id = '{first['id']}'")  # noqa: S608
    await _execute(url, "DELETE FROM release_approvals")
    await _execute(url, f"DELETE FROM release_requests WHERE id = '{first['id']}'")  # noqa: S608
    [deployment] = await _fetch(url, "SELECT release_request_id FROM deployments")
    assert deployment["release_request_id"] is None

    _ok(alembic_args("downgrade", "0025"), url)
    tables = await _fetch(
        url,
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_name IN ('release_requests', 'release_approvals')",
    )
    assert tables == []
    columns = await _fetch(
        url,
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'app_versions' AND column_name = 'change_class'",
    )
    assert columns == []
    [a11] = await _fetch(url, "SELECT implemented, status FROM agents WHERE code = 'A11'")
    assert a11["implemented"] is False and a11["status"] == "disabled"
    _ok(alembic_args("upgrade", "head"), url)
