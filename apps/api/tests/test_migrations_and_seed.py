"""Alembic migration 可升可降；seed 在有／無初始 System Admin 環境變數時行為正確且冪等。

每個測試在同一台 PostgreSQL 上建立拋棄式資料庫，不影響其他測試使用的資料庫。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from app.core.permissions import PERMISSIONS
from tests.conftest import SEED_SCRIPT, alembic_args, run_tool

pytestmark = pytest.mark.integration

ADMIN_EMAIL = "Root.Admin@example.com"
ADMIN_PASSWORD = "seed-admin-password-123"


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


@pytest.fixture
async def scratch_database(database_url: str) -> AsyncIterator[str]:
    name = f"jb_one_scratch_{uuid.uuid4().hex[:12]}"
    admin = await asyncpg.connect(_plain(database_url))
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()
    url = make_url(database_url).set(database=name).render_as_string(hide_password=False)
    try:
        yield url
    finally:
        admin = await asyncpg.connect(_plain(database_url))
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await admin.close()


async def _fetch(url: str, query: str) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(_plain(url))
    try:
        return list(await conn.fetch(query))
    finally:
        await conn.close()


async def _tables(url: str) -> set[str]:
    rows = await _fetch(url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {row["tablename"] for row in rows}


def _ok(args: list[str], url: str, **env: str) -> str:
    result = run_tool(args, url, **env)
    assert result.returncode == 0, result.stderr
    return result.stdout


async def test_migrations_upgrade_and_downgrade(scratch_database: str) -> None:
    _ok(alembic_args("upgrade", "head"), scratch_database)
    tables = await _tables(scratch_database)
    assert {"refresh_tokens", "audit_logs", "users"} <= tables
    columns = await _fetch(
        scratch_database,
        "SELECT column_name, column_default FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = 'password_login_enabled'",
    )
    assert columns and columns[0]["column_default"] == "true"

    _ok(alembic_args("downgrade", "0001"), scratch_database)
    tables = await _tables(scratch_database)
    assert "refresh_tokens" not in tables
    assert "audit_logs" not in tables
    assert not await _fetch(
        scratch_database,
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = 'password_login_enabled'",
    )
    assert not await _fetch(
        scratch_database, "SELECT 1 FROM pg_proc WHERE proname = 'audit_logs_reject_modification'"
    )

    _ok(alembic_args("downgrade", "base"), scratch_database)
    assert await _tables(scratch_database) <= {"alembic_version"}

    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert {"refresh_tokens", "audit_logs"} <= await _tables(scratch_database)


async def test_seed_without_admin_env_creates_no_user(scratch_database: str) -> None:
    _ok(alembic_args("upgrade", "head"), scratch_database)
    output = _ok([str(SEED_SCRIPT)], scratch_database)

    assert "SEED_ADMIN_EMAIL" in output
    assert "略過" in output
    assert (await _fetch(scratch_database, "SELECT count(*) AS n FROM users"))[0]["n"] == 0
    mapping = await _fetch(
        scratch_database,
        "SELECT r.code, count(*) AS n FROM role_permissions rp "
        "JOIN roles r ON r.id = rp.role_id GROUP BY r.code",
    )
    counts = {row["code"]: row["n"] for row in mapping}
    assert len(counts) == 7
    assert counts["system_admin"] == len(PERMISSIONS)


async def test_seed_with_admin_env_creates_admin_once(scratch_database: str) -> None:
    _ok(alembic_args("upgrade", "head"), scratch_database)
    env = {"SEED_ADMIN_EMAIL": ADMIN_EMAIL, "SEED_ADMIN_PASSWORD": ADMIN_PASSWORD}

    first = _ok([str(SEED_SCRIPT)], scratch_database, **env)
    assert "已建立初始 System Admin" in first
    assert ADMIN_PASSWORD not in first

    query = (
        "SELECT u.employee_no, u.username, u.email, u.password_hash, r.code AS role "
        "FROM users u JOIN user_roles ur ON ur.user_id = u.id JOIN roles r ON r.id = ur.role_id"
    )
    rows = await _fetch(scratch_database, query)
    assert len(rows) == 1
    admin = rows[0]
    assert (admin["employee_no"], admin["username"], admin["email"], admin["role"]) == (
        "admin",
        "admin",
        ADMIN_EMAIL,
        "system_admin",
    )
    assert admin["password_hash"].startswith("$argon2id$")

    # 再跑一次（甚至換了密碼）：不重建、不覆寫密碼
    second = _ok(
        [str(SEED_SCRIPT)],
        scratch_database,
        SEED_ADMIN_EMAIL=ADMIN_EMAIL.lower(),
        SEED_ADMIN_PASSWORD="another-password-456",
    )
    assert "已存在" in second
    again = await _fetch(scratch_database, query)
    assert len(again) == 1
    assert again[0]["password_hash"] == admin["password_hash"]


async def test_seed_rejects_short_admin_password(scratch_database: str) -> None:
    _ok(alembic_args("upgrade", "head"), scratch_database)
    result = run_tool(
        [str(SEED_SCRIPT)],
        scratch_database,
        SEED_ADMIN_EMAIL=ADMIN_EMAIL,
        SEED_ADMIN_PASSWORD="short",
    )

    assert result.returncode == 2
    assert "SEED_ADMIN_PASSWORD" in result.stderr
    assert (await _fetch(scratch_database, "SELECT count(*) AS n FROM users"))[0]["n"] == 0
