"""migration 0021 可升可降：自動化流程三張表、event_outbox.target_flow_id（#62）。"""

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

FLOW_TABLES = {"automation_flows", "automation_flow_versions", "automation_flow_runs"}

_SEED_PROJECT = """
WITH org AS (
    INSERT INTO organizations (name, code) VALUES ('測試組織', 'mig-org') RETURNING id
), dept AS (
    INSERT INTO departments (organization_id, name, code)
    SELECT id, '測試部門', 'mig-dept' FROM org RETURNING id
), usr AS (
    INSERT INTO users (employee_no, username, email, department_id)
    SELECT 'MIG001', 'mig', 'mig@example.com', id FROM dept RETURNING id, department_id
)
INSERT INTO projects (name, owner_id, department_id)
SELECT '遷移測試專案', id, department_id FROM usr
"""


async def _columns(url: str, table: str) -> set[str]:
    query = "SELECT column_name FROM information_schema.columns WHERE table_name = '%s'"
    rows = await _fetch(url, query % table)
    return {row["column_name"] for row in rows}


async def _indexes(url: str, table: str) -> dict[str, str]:
    query = "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = '%s'"
    rows = await _fetch(url, query % table)
    return {row["indexname"]: row["indexdef"] for row in rows}


async def test_migration_0021_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0020"), url)
    assert not FLOW_TABLES & await _tables(url)
    assert "target_flow_id" not in await _columns(url, "event_outbox")

    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= FLOW_TABLES
    assert "target_flow_id" in await _columns(url, "event_outbox")

    flow_indexes = await _indexes(url, "automation_flows")
    assert "WHERE" in flow_indexes["ix_automation_flows_due"]
    assert "WHERE" in flow_indexes["ix_automation_flows_subscription"]
    run_indexes = await _indexes(url, "automation_flow_runs")
    assert "UNIQUE" in run_indexes["uq_automation_flow_runs_flow_execution"]
    assert "WHERE" in run_indexes["uq_automation_flow_runs_flow_execution"]
    assert "WHERE" in (await _indexes(url, "event_outbox"))["ix_event_outbox_target_flow_id"]

    await _execute(url, _SEED_PROJECT)
    insert = (
        "INSERT INTO automation_flows (project_id, name, trigger_event_type, cron) "
        "SELECT id, '{name}', '{trigger}', {cron} FROM projects LIMIT 1"
    )
    await _execute(url, insert.format(name="排程", trigger="schedule.tick", cron="'0 9 * * *'"))
    await _execute(
        url, insert.format(name="確認通知", trigger="specification.confirmed", cron="NULL")
    )
    [flow] = await _fetch(
        url, "SELECT status, source, current_version FROM automation_flows WHERE name = '排程'"
    )
    assert (flow["status"], flow["source"], flow["current_version"]) == ("draft", "manual", 1)
    # 排程型一定要有 cron；非排程型不能有 cron
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(url, insert.format(name="沒有cron", trigger="schedule.tick", cron="NULL"))
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url, insert.format(name="多了cron", trigger="agent_task.failed", cron="'* * * * *'")
        )
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(url, insert.format(name="排程", trigger="schedule.tick", cron="'* * * * *'"))

    # 副本事件：降級時會先刪掉，不會變成廣播事件
    await _execute(
        url,
        "INSERT INTO event_outbox (event_type, occurred_at, target_flow_id) "
        "SELECT 'schedule.tick', now(), id FROM automation_flows WHERE name = '排程'",
    )
    await _execute(
        url,
        "INSERT INTO event_outbox (event_type, occurred_at) VALUES ('agent_task.failed', now())",
    )

    _ok(alembic_args("downgrade", "0020"), url)
    assert not FLOW_TABLES & await _tables(url)
    assert "target_flow_id" not in await _columns(url, "event_outbox")
    assert [
        row["event_type"] for row in await _fetch(url, "SELECT event_type FROM event_outbox")
    ] == ["agent_task.failed"]
    _ok(alembic_args("upgrade", "head"), url)
    assert await _tables(url) >= FLOW_TABLES
