"""migration 0009 可升可降：applications 等資料表、既有 Project 回填 Application。

另驗證限制條件與 seed 冪等。
"""

from __future__ import annotations

import re

import asyncpg
import pytest

from app.core.permissions import PERMISSIONS
from tests.conftest import SEED_SCRIPT, alembic_args
from tests.test_agents_migration_seed import (
    _execute,
    _fetch,
    _ok,
    _tables,
    scratch_database,
)

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

NEW_TABLES = {
    "applications",
    "app_versions",
    "deployments",
    "app_role_assignments",
    "app_repositories",
}
CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")

_SETUP = """
WITH org AS (
    INSERT INTO organizations (code, name) VALUES ('mig9', '測試組織') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, code, name) SELECT id, 'mig9', '測試部門' FROM org
    RETURNING id
)
INSERT INTO users (employee_no, username, email, department_id)
SELECT 'M9', 'mig9', 'mig9@example.com', id FROM dept RETURNING id, department_id
"""


async def _columns(url: str, table: str) -> set[str]:
    rows = await _fetch(
        url,
        f"SELECT column_name FROM information_schema.columns WHERE table_name = '{table}'",  # noqa: S608 - table 由測試程式固定
    )
    return {row["column_name"] for row in rows}


async def _project(url: str, name: str, owner: asyncpg.Record) -> str:
    [row] = await _fetch(
        url,
        "INSERT INTO projects (name, owner_id, department_id) "  # noqa: S608 - 值由測試程式固定
        f"VALUES ('{name}', '{owner['id']}', '{owner['department_id']}') RETURNING id",
    )
    return str(row["id"])


async def test_migration_0009_backfills_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0007"), url)
    assert not NEW_TABLES & await _tables(url)
    [owner] = await _fetch(url, _SETUP)
    projects = {
        await _project(url, "IT Request System", owner): "it_request_system_",
        await _project(url, "設備報修", owner): "app_",
        await _project(url, "設備報修", owner): "app_",
        await _project(url, "2026 Budget", owner): "app_2026_budget_",
    }

    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= NEW_TABLES
    assert "manager_user_id" in await _columns(url, "departments")
    assert {"gitea_repo", "test_version_id", "current_version_id", "owner_id"} <= await _columns(
        url, "applications"
    )
    assert {"services", "git_commit_hash", "dsl", "dsl_version"} <= await _columns(
        url, "app_versions"
    )

    rows = await _fetch(
        url,
        "SELECT a.id, a.project_id, a.code, a.name, a.status, a.gitea_repo, a.owner_id, "
        "p.name AS project_name, r.status AS repo_status, r.attempts "
        "FROM applications a JOIN projects p ON p.id = a.project_id "
        "JOIN app_repositories r ON r.application_id = a.id",
    )
    by_project = {str(row["project_id"]): row for row in rows}
    assert set(by_project) == set(projects)
    codes = [row["code"] for row in rows]
    assert len(set(codes)) == len(codes)
    for project_id, prefix in projects.items():
        row = by_project[project_id]
        assert CODE_RE.match(row["code"]), row["code"]
        assert row["code"].startswith(prefix)
        assert row["code"].endswith(project_id.replace("-", "")[:6])
        assert row["name"] == row["project_name"]
        assert row["owner_id"] == owner["id"]
        assert (row["status"], row["gitea_repo"]) == ("draft", None)
        assert (row["repo_status"], row["attempts"]) == ("pending", 0)

    application_id = str(rows[0]["id"])
    project_id = str(rows[0]["project_id"])
    # 一個 Project 只能有一個 Application（ADR-0003）
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            "INSERT INTO applications (project_id, code, name, owner_id, department_id) "  # noqa: S608
            f"VALUES ('{project_id}', 'another_code', 'x', '{owner['id']}', "
            f"'{owner['department_id']}')",
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            "UPDATE applications SET code = 'Bad-Code' "  # noqa: S608
            f"WHERE id = '{application_id}'",
        )
    # 應用角色指派：三選一
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            "INSERT INTO app_role_assignments (application_id, role_code, user_id, department_id) "  # noqa: S608
            f"VALUES ('{application_id}', 'applicant', '{owner['id']}', "
            f"'{owner['department_id']}')",
        )
    await _execute(
        url,
        "INSERT INTO app_role_assignments (application_id, role_code, user_id) "  # noqa: S608
        f"VALUES ('{application_id}', 'applicant', '{owner['id']}')",
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            "INSERT INTO app_role_assignments (application_id, role_code, user_id) "  # noqa: S608
            f"VALUES ('{application_id}', 'applicant', '{owner['id']}')",
        )
    # 版本號在同一應用內唯一
    await _execute(
        url,
        "INSERT INTO app_versions (application_id, version, dsl, dsl_version) "  # noqa: S608
        f"VALUES ('{application_id}', 1, '{{}}', '1.0')",
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            url,
            "INSERT INTO app_versions (application_id, version, dsl, dsl_version) "  # noqa: S608
            f"VALUES ('{application_id}', 1, '{{}}', '1.0')",
        )

    _ok(alembic_args("downgrade", "0007"), url)
    assert not NEW_TABLES & await _tables(url)
    assert "manager_user_id" not in await _columns(url, "departments")
    assert len(await _fetch(url, "SELECT id FROM projects")) == len(projects)

    _ok(alembic_args("upgrade", "head"), url)
    assert len(await _fetch(url, "SELECT id FROM applications")) == len(projects)


async def test_seed_is_idempotent_and_adds_application_permissions(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "head"), url)
    _ok([str(SEED_SCRIPT)], url)
    _ok([str(SEED_SCRIPT)], url)

    codes = {row["code"] for row in await _fetch(url, "SELECT code FROM permissions")}
    assert codes == set(PERMISSIONS)
    assert {"applications.read", "applications.manage", "contracts.confirm", "gitea.admin"} <= codes
    mapping = await _fetch(
        url,
        "SELECT r.code AS role, p.code AS permission FROM role_permissions rp "
        "JOIN roles r ON r.id = rp.role_id JOIN permissions p ON p.id = rp.permission_id",
    )
    pairs = {(row["role"], row["permission"]) for row in mapping}
    assert len(pairs) == len(mapping)  # 跑兩次沒有重複
    assert ("it_admin", "gitea.admin") in pairs
    assert ("it_admin", "applications.manage") in pairs
    assert ("auditor", "applications.read") in pairs
    assert ("auditor", "applications.manage") not in pairs
    assert ("project_owner", "contracts.confirm") in pairs
    assert ("project_owner", "applications.manage") not in pairs
    assert ("general_user", "applications.read") not in pairs
