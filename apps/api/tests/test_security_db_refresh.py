"""弱點資料庫更新失敗 → 一筆 medium 異常（P5-c #74，沿用 Phase 7 的 incidents）。

ops-worker 的 `jb_one_worker.security_db.refresh` 以假下載程式失敗，確認異常寫進資料庫：
規則 `security_db_refresh_failed`、目標 trivy-db、medium、服務 ops-worker；同一個小時內重複失敗
只算同一次（occurrence_key 以小時為單位）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models import Incident
from app.services.alert_rule_catalog import RULES_BY_CODE, SECURITY_DB_REFRESH_FAILED
from jb_one_worker.security_db import (
    DownloadResult,
    SecurityDbSettings,
    override_security_db,
    refresh,
)

pytestmark = pytest.mark.integration


async def _incidents(database_url: str) -> list[Incident]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            rows = await session.scalars(
                select(Incident).where(Incident.rule_code == SECURITY_DB_REFRESH_FAILED)
            )
            return list(rows.all())
    finally:
        await engine.dispose()


async def _clear(database_url: str) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                delete(Incident).where(Incident.rule_code == SECURITY_DB_REFRESH_FAILED)
            )
    finally:
        await engine.dispose()


async def test_refresh_failure_creates_a_medium_incident(
    migrated_database: str, tmp_path: Path
) -> None:
    await _clear(migrated_database)
    definition = RULES_BY_CODE[SECURITY_DB_REFRESH_FAILED]
    assert (definition.severity, definition.source, definition.service) == (
        "medium",
        "internal",
        "ops-worker",
    )
    settings = SecurityDbSettings(security_db_dir=str(tmp_path))
    with override_security_db(
        settings=settings, downloader=lambda s: DownloadResult(False, "連不上 ghcr.io")
    ):
        first = await refresh()
        second = await refresh()

    assert first.status == second.status == "failed"
    [incident] = await _incidents(migrated_database)
    assert incident.severity == "medium" and incident.status == "open"
    assert incident.target == "trivy-db" and incident.service == "ops-worker"
    assert incident.summary == "連不上 ghcr.io"
    assert incident.occurrence_count == 1  # 同一個小時內重複失敗只算一次
    await _clear(migrated_database)
