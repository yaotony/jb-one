"""依賴服務檢查：PostgreSQL 簡單查詢、Redis ping，逐項回報。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.database import ping_database
from app.core.logging import get_logger
from app.core.redis import RedisManager
from app.schemas.health import DependencyCheck

logger = get_logger(__name__)


async def _run_check(
    name: Literal["database", "redis"],
    probe: Callable[[], Awaitable[object]],
    timeout_seconds: float,
) -> DependencyCheck:
    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds):
            await probe()
    except Exception as exc:
        # 只回報例外類別，不回傳例外訊息：訊息可能含主機位址或連線字串。
        logger.warning("dependency_check_failed", check=name, error_type=type(exc).__name__)
        return DependencyCheck(name=name, status="error", error=type(exc).__name__)
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return DependencyCheck(name=name, status="ok", latency_ms=latency_ms)


async def check_dependencies(
    engine: AsyncEngine,
    redis: RedisManager,
    timeout_seconds: float,
) -> list[DependencyCheck]:
    results = await asyncio.gather(
        _run_check("database", lambda: ping_database(engine), timeout_seconds),
        _run_check("redis", redis.ping, timeout_seconds),
    )
    return list(results)
