"""migration 0018 可升可降（P4-f #54）：`app_secrets` 與部署的 `waiting_secrets` 狀態。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import _execute, _fetch, _ok, _tables, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

_SETUP = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig18', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig18', '測試部門' FROM org
    RETURNING id
), usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'M18', 'mig18', 'mig18@example.com', id FROM dept RETURNING id, department_id
), proj AS (
    INSERT INTO projects (name, owner_id, department_id)
    SELECT 'Migration 18', id, department_id FROM usr RETURNING id, owner_id, department_id
), app AS (
    INSERT INTO applications (project_id, code, name, owner_id, department_id)
    SELECT id, 'mig18_app', 'Migration 18', owner_id, department_id FROM proj RETURNING id
)
INSERT INTO app_versions (application_id, version, dsl, dsl_version)
SELECT id, 1, '{}'::jsonb, '1.0' FROM app
RETURNING id, application_id
"""


async def test_migration_0018_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0017"), url)
    assert "app_secrets" not in await _tables(url)
    [version] = await _fetch(url, _SETUP)
    app_id, version_id = version["application_id"], version["id"]
    waiting_sql = (
        "INSERT INTO deployments (application_id, app_version_id, status) "  # noqa: S608
        f"VALUES ('{app_id}', '{version_id}', 'waiting_secrets')"
    )
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, waiting_sql)

    # 0025（P5-e1）之後 deployments.triggered_by、app_secrets.environment 必填，這裡停在 0024
    _ok(alembic_args("upgrade", "0024"), url)
    assert "app_secrets" in await _tables(url)
    await _execute(url, waiting_sql)
    await _execute(
        url,
        "INSERT INTO app_secrets (application_id, name, value_ciphertext) "  # noqa: S608
        f"VALUES ('{app_id}', 'ERP_API_KEY', 'gAAAA-ciphertext')",
    )
    # 同應用同名稱唯一、名稱格式（大寫英數底線）
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            "INSERT INTO app_secrets (application_id, name, value_ciphertext) "  # noqa: S608
            f"VALUES ('{app_id}', 'ERP_API_KEY', 'x')",
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            "INSERT INTO app_secrets (application_id, name, value_ciphertext) "  # noqa: S608
            f"VALUES ('{app_id}', 'erp-key', 'x')",
        )

    # 降級：等待憑證的部署改成 failed，app_secrets 刪除
    _ok(alembic_args("downgrade", "0017"), url)
    assert "app_secrets" not in await _tables(url)
    statuses = {r["status"] for r in await _fetch(url, "SELECT status FROM deployments")}
    assert statuses == {"failed"}
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, waiting_sql)

    _ok(alembic_args("upgrade", "head"), url)
    assert "app_secrets" in await _tables(url)
