"""migration 0008 可升可降：event_outbox、automation_delivery_state（#69）。

n8n 的 schema 與受限 Role 不在 migration 裡（compose 的 n8n-db-init 建立），
這裡也確認 0008 沒有碰它。
"""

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


async def test_migration_0008_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0007"), url)
    assert "event_outbox" not in await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
    assert {"event_outbox", "automation_delivery_state"} <= await _tables(url)
    schemas = {row["nspname"] for row in await _fetch(url, "SELECT nspname FROM pg_namespace")}
    assert "n8n" not in schemas
    indexes = {
        row["indexname"]
        for row in await _fetch(
            url, "SELECT indexname FROM pg_indexes WHERE tablename = 'event_outbox'"
        )
    }
    assert "ix_event_outbox_status_next_attempt_at" in indexes

    await _execute(
        url,
        "INSERT INTO event_outbox (event_type, occurred_at, payload) "
        "VALUES ('specification.confirmed', now(), '{}')",
    )
    [row] = await _fetch(
        url, "SELECT status, attempts, next_attempt_at, locked_until FROM event_outbox"
    )
    assert row["status"] == "pending" and row["attempts"] == 0
    assert row["next_attempt_at"] is not None and row["locked_until"] is None
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            "INSERT INTO event_outbox (event_type, occurred_at, status) "
            "VALUES ('x', now(), 'sent')",
        )

    _ok(alembic_args("downgrade", "0007"), url)
    assert "event_outbox" not in await _tables(url)
    assert "automation_delivery_state" not in await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)
