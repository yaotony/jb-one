"""migration 0030 可升可降：`automation_flows` 的 Workflow Agent 欄位（P6-g2 #72）。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args
from tests.test_agents_migration_seed import _execute, _fetch, _ok, scratch_database
from tests.test_automation_flows_migration import _SEED_PROJECT, _columns, _indexes

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

AGENT_COLUMNS = {"source_task_id", "agent_key", "agent_spec"}
_INSERT = (
    "INSERT INTO automation_flows (project_id, name, trigger_event_type, source, agent_key) "
    "SELECT id, '{name}', 'approval.overdue', '{source}', {key} FROM projects LIMIT 1"
)


async def test_migration_0030_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0029"), url)
    assert not AGENT_COLUMNS & await _columns(url, "automation_flows")

    _ok(alembic_args("upgrade", "head"), url)
    assert await _columns(url, "automation_flows") >= AGENT_COLUMNS
    indexes = await _indexes(url, "automation_flows")
    key_index = indexes["uq_automation_flows_project_agent_key"]
    assert "UNIQUE" in key_index and "WHERE" in key_index
    assert "ix_automation_flows_source_task_id" in indexes

    await _execute(url, _SEED_PROJECT)
    await _execute(url, _INSERT.format(name="手動", source="manual", key="NULL"))
    await _execute(url, _INSERT.format(name="AI 甲", source="agent", key="'overdue'"))
    # 同一個 Project 的 agent_key 不能重複；只有 agent 來源能有 agent_key
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(url, _INSERT.format(name="AI 乙", source="agent", key="'overdue'"))
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, _INSERT.format(name="手動乙", source="manual", key="'x'"))
    # 沒有 key 的 agent 流程可以有很多條（partial unique 不算 NULL）
    await _execute(url, _INSERT.format(name="AI 丙", source="agent", key="NULL"))
    await _execute(url, _INSERT.format(name="AI 丁", source="agent", key="NULL"))

    _ok(alembic_args("downgrade", "0029"), url)
    assert not AGENT_COLUMNS & await _columns(url, "automation_flows")
    rows = await _fetch(url, "SELECT name FROM automation_flows ORDER BY name")
    assert len(rows) == 4  # 降級只刪欄位，流程保留
    _ok(alembic_args("upgrade", "head"), url)
    assert await _columns(url, "automation_flows") >= AGENT_COLUMNS
