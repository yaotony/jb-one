"""migration 0003：project_members 可升可降，升級時補上既有專案的 owner 成員。"""

from __future__ import annotations

import pytest

# scratch_database 是拋棄式資料庫 fixture，pytest 依名稱從這個模組取用
from tests.conftest import alembic_args
from tests.test_migrations_and_seed import (  # noqa: F401
    _fetch,
    _ok,
    _tables,
    scratch_database,
)

pytestmark = pytest.mark.integration


async def test_project_members_migration_up_down_and_backfill(scratch_database: str) -> None:  # noqa: F811
    _ok(alembic_args("upgrade", "0002"), scratch_database)
    assert "project_members" not in await _tables(scratch_database)

    # 0003 之前就存在的專案
    await _fetch(
        scratch_database,
        """
        WITH org AS (INSERT INTO organizations (name, code) VALUES ('o', 'o') RETURNING id),
        dept AS (
            INSERT INTO departments (organization_id, name, code)
            SELECT id, 'd', 'd' FROM org RETURNING id
        ),
        usr AS (
            INSERT INTO users (employee_no, username, email, department_id)
            SELECT 'e1', 'u1', 'u1@example.com', id FROM dept RETURNING id, department_id
        )
        INSERT INTO projects (name, owner_id, department_id)
        SELECT 'legacy', id, department_id FROM usr
        """,
    )

    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert "project_members" in await _tables(scratch_database)
    rows = await _fetch(
        scratch_database,
        "SELECT pm.role, p.owner_id = pm.user_id AS is_owner FROM project_members pm "
        "JOIN projects p ON p.id = pm.project_id",
    )
    assert [(row["role"], row["is_owner"]) for row in rows] == [("owner", True)]

    constraints = {
        row["conname"]
        for row in await _fetch(
            scratch_database,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'project_members'::regclass",
        )
    }
    assert "uq_project_members_project_id_user_id" in constraints
    assert "ck_project_members_role_valid" in constraints

    _ok(alembic_args("downgrade", "0002"), scratch_database)
    assert "project_members" not in await _tables(scratch_database)
    assert "projects" in await _tables(scratch_database)

    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert "project_members" in await _tables(scratch_database)
