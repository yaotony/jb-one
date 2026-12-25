"""Redis 管理器對真實 Redis 的整合測試。"""

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

from app.core.redis import RedisManager

pytestmark = pytest.mark.integration


@pytest.fixture
async def redis(redis_url: str) -> AsyncIterator[RedisManager]:
    manager = RedisManager(redis_url)
    yield manager
    await manager.close()


@pytest.fixture
async def key(redis: RedisManager) -> AsyncIterator[str]:
    key = f"test:{uuid4()}"
    yield key
    await redis.delete(key)


async def test_ping(redis: RedisManager) -> None:
    await redis.ping()


async def test_set_get_delete(redis: RedisManager, key: str) -> None:
    assert await redis.get(key) is None

    await redis.set(key, "值")
    assert await redis.get(key) == "值"

    assert await redis.delete(key) is True
    assert await redis.get(key) is None
    assert await redis.delete(key) is False


async def test_expire_removes_key(redis: RedisManager, key: str) -> None:
    assert await redis.expire(key, 1) is False

    await redis.set(key, "value")
    assert await redis.expire(key, 1) is True
    assert await redis.get(key) == "value"

    await asyncio.sleep(1.2)
    assert await redis.get(key) is None


async def test_set_with_ttl_removes_key(redis: RedisManager, key: str) -> None:
    await redis.set(key, "value", ttl_seconds=1)
    assert await redis.get(key) == "value"

    await asyncio.sleep(1.2)
    assert await redis.get(key) is None
