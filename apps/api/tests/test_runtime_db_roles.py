"""migration 0010：`runtime`、`runtime_admin` 資料庫角色的屬性、權限、冪等與降級。

角色屬於整個 cluster；每個測試用 scratch database，但降級時角色可能因為別的資料庫仍有權限而保留，
所以斷言都用「權限」而不是「角色不存在」。
"""

from __future__ import annotations

import secrets
import uuid

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from tests.conftest import alembic_args, run_tool
from tests.test_agents_migration_seed import _fetch, _ok, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]


def _passwords() -> dict[str, str]:
    return {
        "RUNTIME_DB_PASSWORD": secrets.token_hex(12),
        "RUNTIME_ADMIN_DB_PASSWORD": secrets.token_hex(12),
    }


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def _as_role(url: str, role: str, password: str) -> str:
    return make_url(url).set(username=role, password=password).render_as_string(hide_password=False)


async def _connect(url: str, role: str, password: str) -> asyncpg.Connection:
    return await asyncpg.connect(_plain(_as_role(url, role, password)))


def _upgrade(url: str) -> dict[str, str]:
    passwords = _passwords()
    result = run_tool(alembic_args("upgrade", "head"), url, **passwords)
    assert result.returncode == 0, result.stderr
    # 密碼不出現在 migration 的輸出
    for value in passwords.values():
        assert value not in result.stdout + result.stderr
    return passwords


async def test_runtime_role_can_read_only_granted_tables_and_user_columns(
    scratch_database: str,
) -> None:
    passwords = _upgrade(scratch_database)
    conn = await _connect(scratch_database, "runtime", passwords["RUNTIME_DB_PASSWORD"])
    try:
        assert await conn.fetchval("SELECT count(*) FROM applications") == 0
        for table in ("app_versions", "app_role_assignments", "departments", "user_roles", "roles"):
            await conn.fetchval(f"SELECT count(*) FROM {table}")  # noqa: S608 - 固定表名
        await conn.fetch("SELECT id, username, employee_no, email, status FROM users")
        for denied in (
            "SELECT password_hash FROM users",
            "SELECT external_subject FROM users",
            "SELECT last_login_at FROM users",
            "SELECT * FROM users",
            "SELECT * FROM audit_logs",
            "SELECT * FROM app_repositories",
            "SELECT * FROM llm_calls",
            "SELECT * FROM projects",
        ):
            with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
                await conn.fetch(denied)
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("UPDATE departments SET name = name")
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("CREATE SCHEMA runtime_probe")
    finally:
        await conn.close()


async def test_runtime_admin_can_create_schema_and_roles_but_not_read_tables(
    scratch_database: str,
) -> None:
    passwords = _upgrade(scratch_database)
    suffix = uuid.uuid4().hex[:10]
    schema = role = f"app_probe_{suffix}_test"
    conn = await _connect(scratch_database, "runtime_admin", passwords["RUNTIME_ADMIN_DB_PASSWORD"])
    try:
        try:
            await conn.execute(f'CREATE SCHEMA "{schema}"')
            await conn.execute(f'CREATE ROLE "{role}" NOLOGIN')
            with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
                await conn.fetch("SELECT * FROM applications")
        finally:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}"')
            await conn.execute(f'DROP ROLE IF EXISTS "{role}"')
    finally:
        await conn.close()


async def test_role_attributes_and_no_membership_for_platform_owner(scratch_database: str) -> None:
    _upgrade(scratch_database)
    rows = {
        row["rolname"]: row
        for row in await _fetch(
            scratch_database,
            "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolcanlogin, "
            "rolreplication, rolbypassrls FROM pg_roles "
            "WHERE rolname IN ('runtime', 'runtime_admin')",
        )
    }
    runtime, admin = rows["runtime"], rows["runtime_admin"]
    for row in (runtime, admin):
        assert row["rolcanlogin"] is True
        assert not (row["rolsuper"] or row["rolcreatedb"] or row["rolreplication"])
        assert row["rolbypassrls"] is False
        assert row["rolinherit"] is False
    assert runtime["rolcreaterole"] is False
    assert admin["rolcreaterole"] is True

    [count] = await _fetch(
        scratch_database,
        "SELECT count(*) AS n FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
        "WHERE r.rolname IN ('runtime', 'runtime_admin') "
        "AND m.member = (SELECT oid FROM pg_roles WHERE rolname = current_user)",
    )
    assert count["n"] == 0
    [any_member] = await _fetch(
        scratch_database,
        "SELECT count(*) AS n FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
        "WHERE r.rolname IN ('runtime', 'runtime_admin')",
    )
    assert any_member["n"] == 0


async def test_downgrade_revokes_privileges_and_upgrade_is_repeatable(
    scratch_database: str,
) -> None:
    _upgrade(scratch_database)
    _ok(alembic_args("downgrade", "0016"), scratch_database)
    exists = await _fetch(scratch_database, "SELECT 1 FROM pg_roles WHERE rolname = 'runtime'")
    if exists:  # 其他資料庫仍有權限時角色會保留，但這個資料庫的權限一定被收回
        [priv] = await _fetch(
            scratch_database,
            "SELECT has_table_privilege('runtime', 'public.applications', 'SELECT') AS t, "
            "has_column_privilege('runtime', 'public.users', 'email', 'SELECT') AS c",
        )
        assert priv["t"] is False and priv["c"] is False

    passwords = _upgrade(scratch_database)
    _ok(alembic_args("upgrade", "head"), scratch_database)  # 重跑不出錯
    conn = await _connect(scratch_database, "runtime", passwords["RUNTIME_DB_PASSWORD"])
    try:
        assert await conn.fetchval("SELECT count(*) FROM applications") == 0
    finally:
        await conn.close()


async def test_production_requires_runtime_passwords(scratch_database: str) -> None:
    result = run_tool(alembic_args("upgrade", "head"), scratch_database, APP_ENV="production")
    assert result.returncode != 0
    assert "RUNTIME_DB_PASSWORD" in result.stderr
