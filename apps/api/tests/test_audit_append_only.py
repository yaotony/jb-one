"""audit_logs append-only：UPDATE、DELETE、TRUNCATE 都被資料庫拒絕。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.models import AuditLog

pytestmark = pytest.mark.integration


@pytest.fixture
async def engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(migrated_database)
    yield engine
    await engine.dispose()


async def _insert(engine: AsyncEngine) -> uuid.UUID:
    async with engine.begin() as conn:
        audit_id = await conn.scalar(
            insert(AuditLog)
            .values(action="test.append_only", resource_type="test", details={"n": 1})
            .returning(AuditLog.id)
        )
    assert isinstance(audit_id, uuid.UUID)
    return audit_id


async def test_insert_and_select_are_allowed(engine: AsyncEngine) -> None:
    audit_id = await _insert(engine)
    async with engine.connect() as conn:
        assert await conn.scalar(select(AuditLog.action).where(AuditLog.id == audit_id)) == (
            "test.append_only"
        )


async def test_update_is_rejected(engine: AsyncEngine) -> None:
    audit_id = await _insert(engine)
    with pytest.raises(DBAPIError, match="append-only"):
        async with engine.begin() as conn:
            await conn.execute(
                update(AuditLog).where(AuditLog.id == audit_id).values(action="tampered")
            )

    async with engine.connect() as conn:
        assert await conn.scalar(select(AuditLog.action).where(AuditLog.id == audit_id)) == (
            "test.append_only"
        )


async def test_delete_is_rejected(engine: AsyncEngine) -> None:
    audit_id = await _insert(engine)
    with pytest.raises(DBAPIError, match="append-only"):
        async with engine.begin() as conn:
            await conn.execute(delete(AuditLog).where(AuditLog.id == audit_id))

    async with engine.connect() as conn:
        count = await conn.scalar(select(func.count()).where(AuditLog.id == audit_id))
    assert count == 1


async def test_truncate_is_rejected(engine: AsyncEngine) -> None:
    await _insert(engine)
    with pytest.raises(DBAPIError, match="append-only"):
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE audit_logs"))
