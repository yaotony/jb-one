"""實際連線各依賴，逐項回報狀態。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Literal

from app.core.database import Database
from app.core.redis import RedisManager
from app.schemas.health import DependencyCheck

logger = logging.getLogger(__name__)


async def _check(
    name: Literal["postgresql", "redis"],
    ping: Callable[[], Awaitable[None]],
    timeout_seconds: float,
) -> DependencyCheck:
    try:
        async with asyncio.timeout(timeout_seconds):
            await ping()
    except Exception as exc:
        # 只記例外類別：訊息可能帶主機或帳號
        logger.warning(
            "依賴檢查失敗", extra={"dependency": name, "error_type": type(exc).__name__}
        )
        return DependencyCheck(name=name, status="error")
    return DependencyCheck(name=name, status="ok")


async def check_dependencies(
    database: Database, redis: RedisManager, timeout_seconds: float
) -> list[DependencyCheck]:
    return list(
        await asyncio.gather(
            _check("postgresql", database.ping, timeout_seconds),
            _check("redis", redis.ping, timeout_seconds),
        )
    )
