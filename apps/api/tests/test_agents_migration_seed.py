"""migration 0005（agents、llm_calls）可升可降；Agent seed 冪等且不覆寫 IT Admin 調過的設定。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from tests.conftest import SEED_SCRIPT, alembic_args, run_tool

pytestmark = pytest.mark.integration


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


async def _execute(url: str, query: str) -> None:
    conn = await asyncpg.connect(_plain(url))
    try:
        await conn.execute(query)
    finally:
        await conn.close()


async def _tables(url: str) -> set[str]:
    rows = await _fetch(url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {row["tablename"] for row in rows}


def _ok(args: list[str], url: str) -> str:
    result = run_tool(args, url)
    assert result.returncode == 0, result.stderr
    return result.stdout


async def test_migration_0005_upgrades_and_downgrades(scratch_database: str) -> None:
    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert {"agents", "llm_calls"} <= await _tables(scratch_database)
    columns = {
        row["column_name"]
        for row in await _fetch(
            scratch_database,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'llm_calls'",
        )
    }
    assert {
        "provider",
        "model",
        "input_tokens",
        "output_tokens",
        "latency_ms",
        "cost_twd",
        "masked_hits",
        "masked_prompt_hash",
        "task_id",
        "agent_code",
        "project_id",
        "status",
        "error_code",
    } <= columns
    agent_columns = {
        row["column_name"]
        for row in await _fetch(
            scratch_database,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'agents'",
        )
    }
    assert "system_prompt" not in agent_columns
    assert "tool_permissions" not in agent_columns
    assert "implemented" in agent_columns

    _ok(alembic_args("downgrade", "0004"), scratch_database)
    tables = await _tables(scratch_database)
    assert "agents" not in tables
    assert "llm_calls" not in tables
    assert {"project_members", "conversations"} <= tables

    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert {"agents", "llm_calls"} <= await _tables(scratch_database)


async def test_unimplemented_agent_cannot_be_enabled(scratch_database: str) -> None:
    """資料庫 CHECK：未實作的 Agent 不能是 enabled（P5-b1 #75 起 12 個都已實作，改用暫時改回
    未實作的 A09 驗證）。"""
    _ok(alembic_args("upgrade", "head"), scratch_database)
    _ok([str(SEED_SCRIPT)], scratch_database)
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(scratch_database, "UPDATE agents SET implemented = false WHERE code = 'A09'")


async def test_agent_seed_is_idempotent_and_keeps_admin_settings(scratch_database: str) -> None:
    _ok(alembic_args("upgrade", "head"), scratch_database)
    output = _ok([str(SEED_SCRIPT)], scratch_database)
    assert "Agent 12" in output

    rows = await _fetch(scratch_database, "SELECT * FROM agents ORDER BY code")
    assert [row["code"] for row in rows] == [f"A{n:02d}" for n in range(1, 13)]
    assert [row["code"] for row in rows if row["implemented"]] == [
        "A01",
        "A02",
        "A03",
        "A04",
        "A05",
        "A06",
        "A07",
        "A08",
        "A09",
        "A10",
        "A11",
        "A12",
    ]
    # A12 Maintenance Agent（#57）已實作但預設停用（會自動動手，由 IT Admin 決定何時打開）
    status = {row["code"]: row["status"] for row in rows}
    assert status["A01"] == status["A02"] == status["A03"] == "enabled"
    assert status["A05"] == status["A06"] == status["A07"] == "enabled"  # #53
    assert status["A04"] == status["A08"] == "enabled"  # #86
    assert status["A12"] == "disabled"
    assert status["A10"] == "enabled"  # P5-c #74：平台邏輯
    assert status["A11"] == "enabled"  # P5-e2 #77：平台邏輯
    assert status["A09"] == "enabled"  # P5-b1 #75：平台邏輯
    # P5-b1 #75 起沒有未實作的 Agent；有的話一律 disabled
    assert {row["status"] for row in rows if not row["implemented"]} <= {"disabled"}

    # IT Admin 調整 A02 的模型、預算、逾時、重試並停用；有人改壞了名稱
    await _execute(
        scratch_database,
        "UPDATE agents SET model_name = 'claude-opus-5-5', token_budget = 12345, "
        "timeout_seconds = 77, max_retries = 5, status = 'disabled', name = '亂改的名稱' "
        "WHERE code = 'A02'",
    )
    before = await _fetch(scratch_database, "SELECT id, code FROM agents ORDER BY code")

    _ok([str(SEED_SCRIPT)], scratch_database)
    (a02,) = await _fetch(scratch_database, "SELECT * FROM agents WHERE code = 'A02'")
    assert a02["model_name"] == "claude-opus-5-5"
    assert a02["token_budget"] == 12345
    assert a02["timeout_seconds"] == 77
    assert a02["max_retries"] == 5
    assert a02["status"] == "disabled"
    assert a02["name"] == "Requirement Agent"  # 程式碼決定的欄位會被同步回來
    after = await _fetch(scratch_database, "SELECT id, code FROM agents ORDER BY code")
    assert [tuple(r) for r in after] == [tuple(r) for r in before]


async def test_seed_enables_agent_that_just_became_implemented(scratch_database: str) -> None:
    """#52：升級前 A03 是未實作（被強制 disabled），重跑 seed 後改成 implemented＋enabled；
    之後 IT Admin 停用的設定不再被覆寫。"""
    _ok(alembic_args("upgrade", "head"), scratch_database)
    _ok([str(SEED_SCRIPT)], scratch_database)
    await _execute(
        scratch_database,
        "UPDATE agents SET implemented = false, status = 'disabled' WHERE code = 'A03'",
    )
    _ok([str(SEED_SCRIPT)], scratch_database)
    (a03,) = await _fetch(scratch_database, "SELECT * FROM agents WHERE code = 'A03'")
    assert a03["implemented"] is True and a03["status"] == "enabled"

    await _execute(scratch_database, "UPDATE agents SET status = 'disabled' WHERE code = 'A03'")
    _ok([str(SEED_SCRIPT)], scratch_database)
    (a03,) = await _fetch(scratch_database, "SELECT * FROM agents WHERE code = 'A03'")
    assert a03["status"] == "disabled"


async def test_seed_applies_defaults_when_code_agents_become_implemented(
    scratch_database: str,
) -> None:
    """#53：升級前 A05～A07 未實作（被強制 disabled、設定是舊預設），重跑 seed 後改成已實作、
    enabled，執行設定換成程式碼的預設值（max_retries＝自動修正輪數 3）；
    之後 IT Admin 的調整保留。"""
    _ok(alembic_args("upgrade", "head"), scratch_database)
    _ok([str(SEED_SCRIPT)], scratch_database)
    await _execute(
        scratch_database,
        "UPDATE agents SET implemented = false, status = 'disabled', max_retries = 2, "
        "token_budget = 5000, timeout_seconds = 30 WHERE code IN ('A05', 'A06', 'A07')",
    )
    _ok([str(SEED_SCRIPT)], scratch_database)
    rows = await _fetch(
        scratch_database,
        "SELECT * FROM agents WHERE code IN ('A05', 'A06', 'A07') ORDER BY code",
    )
    assert [(r["implemented"], r["status"], r["max_retries"]) for r in rows] == [
        (True, "enabled", 3)
    ] * 3
    assert [(r["token_budget"], r["timeout_seconds"]) for r in rows] == [
        (300_000, 900),
        (600_000, 1_800),
        (600_000, 1_800),
    ]

    await _execute(scratch_database, "UPDATE agents SET max_retries = 1 WHERE code = 'A06'")
    _ok([str(SEED_SCRIPT)], scratch_database)
    (a06,) = await _fetch(scratch_database, "SELECT * FROM agents WHERE code = 'A06'")
    assert a06["max_retries"] == 1


async def test_seed_keeps_maintenance_agent_disabled_when_it_becomes_implemented(
    scratch_database: str,
) -> None:
    """Phase 7 整合：升級前 A12 是未實作，重跑 seed 後變成 implemented，但維持預設的 disabled
    （A12 會自動執行修復動作，由 IT Admin 決定何時打開，#57）。"""
    _ok(alembic_args("upgrade", "head"), scratch_database)
    _ok([str(SEED_SCRIPT)], scratch_database)
    await _execute(
        scratch_database,
        "UPDATE agents SET implemented = false, status = 'disabled' WHERE code = 'A12'",
    )
    _ok([str(SEED_SCRIPT)], scratch_database)
    (a12,) = await _fetch(scratch_database, "SELECT * FROM agents WHERE code = 'A12'")
    assert a12["implemented"] is True and a12["status"] == "disabled"


async def test_seed_applies_defaults_when_metadata_agents_become_implemented(
    scratch_database: str,
) -> None:
    """#86：升級前 A04、A08 未實作（被強制 disabled、設定是舊預設），重跑 seed 後改成已實作、
    enabled；A04 套用 300_000／900／2 的預設值，之後 IT Admin 的調整保留。"""
    _ok(alembic_args("upgrade", "head"), scratch_database)
    _ok([str(SEED_SCRIPT)], scratch_database)
    await _execute(
        scratch_database,
        "UPDATE agents SET implemented = false, status = 'disabled', max_retries = 5, "
        "token_budget = 5000, timeout_seconds = 30 WHERE code IN ('A04', 'A08')",
    )
    _ok([str(SEED_SCRIPT)], scratch_database)
    rows = await _fetch(
        scratch_database, "SELECT * FROM agents WHERE code IN ('A04', 'A08') ORDER BY code"
    )
    assert [(r["implemented"], r["status"]) for r in rows] == [(True, "enabled")] * 2
    a04, a08 = rows
    assert (a04["token_budget"], a04["timeout_seconds"], a04["max_retries"]) == (300_000, 900, 2)
    assert (a08["token_budget"], a08["timeout_seconds"], a08["max_retries"]) == (200_000, 600, 2)

    await _execute(scratch_database, "UPDATE agents SET max_retries = 1 WHERE code = 'A04'")
    _ok([str(SEED_SCRIPT)], scratch_database)
    (a04,) = await _fetch(scratch_database, "SELECT * FROM agents WHERE code = 'A04'")
    assert a04["max_retries"] == 1
