"""Redis 管理器整合測試：對真實 Redis 執行，不 mock。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest

from app.core.redis import RedisManager

pytestmark = pytest.mark.integration


@pytest.fixture
async def manager(redis_url: str) -> AsyncIterator[RedisManager]:
    redis = RedisManager(redis_url)
    try:
        yield redis
    finally:
        await redis.close()


@pytest.fixture
def key() -> str:
    return f"test:redis-manager:{uuid.uuid4()}"


async def test_ping(manager: RedisManager) -> None:
    assert await manager.ping() is True


async def test_set_get_delete(manager: RedisManager, key: str) -> None:
    assert await manager.set(key, "value-1") is True
    assert await manager.get(key) == "value-1"
    assert await manager.delete(key) == 1
    assert await manager.get(key) is None
    assert await manager.delete(key) == 0


async def test_set_with_ttl(manager: RedisManager, key: str) -> None:
    try:
        await manager.set(key, "v", ttl_seconds=30)
        remaining = await manager.ttl(key)
        assert 0 < remaining <= 30
    finally:
        await manager.delete(key)


async def test_expire_makes_key_disappear(manager: RedisManager, key: str) -> None:
    await manager.set(key, "v")
    assert await manager.ttl(key) == -1
    assert await manager.expire(key, 1) is True
    await asyncio.sleep(1.5)
    assert await manager.get(key) is None
    assert await manager.ttl(key) == -2


async def test_expire_on_missing_key_returns_false(manager: RedisManager, key: str) -> None:
    assert await manager.expire(key, 10) is False
