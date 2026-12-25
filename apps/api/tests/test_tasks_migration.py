"""migration 0006（agent_tasks、agent_executions、task_events、specifications）可升可降。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import (
    _execute,
    _fetch,
    _ok,
    _tables,
    scratch_database,
)

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

NEW_TABLES = {"agent_tasks", "agent_executions", "task_events", "specifications"}


async def _foreign_keys(url: str, table: str) -> set[str]:
    rows = await _fetch(
        url,
        f"SELECT conname FROM pg_constraint WHERE contype = 'f' AND conrelid = '{table}'::regclass",  # noqa: S608 - table 由測試程式固定
    )
    return {row["conname"] for row in rows}


async def test_migration_0006_upgrades_and_downgrades(scratch_database: str) -> None:
    _ok(alembic_args("upgrade", "0005"), scratch_database)
    # 0005 時期寫入的 task_id 沒有對應任務；升級時要清成 NULL 才能加 FK
    await _execute(
        scratch_database,
        "INSERT INTO llm_calls (provider, model, status, masked_prompt_hash, task_id) "
        "VALUES ('anthropic', 'm', 'succeeded', 'h', gen_random_uuid())",
    )
    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert await _tables(scratch_database) >= NEW_TABLES
    [row] = await _fetch(scratch_database, "SELECT task_id FROM llm_calls")
    assert row["task_id"] is None
    assert "fk_messages_task_id_agent_tasks" in await _foreign_keys(scratch_database, "messages")
    assert "fk_llm_calls_task_id_agent_tasks" in await _foreign_keys(scratch_database, "llm_calls")
    columns = {
        r["column_name"]
        for r in await _fetch(
            scratch_database,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'agent_tasks'",
        )
    }
    assert {
        "parent_task_id",
        "conversation_id",
        "stage",
        "order_index",
        "budget_tokens",
        "timeout_seconds",
        "max_retries",
        "retry_count",
        "cancel_requested",
        "result",
        "error",
        "implemented",
        "started_at",
        "completed_at",
    } <= columns
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            scratch_database,
            "INSERT INTO agent_tasks (project_id, agent_code, task_type, name, status, "
            "budget_tokens, timeout_seconds) SELECT gen_random_uuid(), 'A01', 'x', 'x', "
            "'paused', 1, 1",
        )

    _ok(alembic_args("downgrade", "0005"), scratch_database)
    tables = await _tables(scratch_database)
    assert not NEW_TABLES & tables
    assert {"agents", "llm_calls", "messages"} <= tables
    assert "fk_messages_task_id_agent_tasks" not in await _foreign_keys(
        scratch_database, "messages"
    )

    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert await _tables(scratch_database) >= NEW_TABLES
