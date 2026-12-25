"""測試共用設定。

所有測試都透過 httpx.AsyncClient 對 ASGI app 發 HTTP 請求。

需要真實服務的測試標記 `integration`：
- 連線位址取自環境變數 DATABASE_URL、REDIS_URL。
- 本機沒有服務時自動 skip；CI 設定 REQUIRE_SERVICES=1，服務不可用時直接失敗，
  確保整合測試在 CI 上一定有真的執行。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis

from app.core.config import Settings
from app.main import create_app

# 刻意指向沒有服務的位址（port 1），用來模擬依賴不可用。
UNREACHABLE_DATABASE_URL = "postgresql+asyncpg://nobody:unused@127.0.0.1:1/unreachable"
UNREACHABLE_REDIS_URL = "redis://127.0.0.1:1/0"

_REQUIRE_SERVICES = os.environ.get("REQUIRE_SERVICES") == "1"


def _env_database_url() -> str | None:
    return os.environ.get("DATABASE_URL")


def _env_redis_url() -> str | None:
    return os.environ.get("REDIS_URL")


async def _database_reachable(url: str) -> bool:
    try:
        conn = await asyncpg.connect(
            url.replace("postgresql+asyncpg://", "postgresql://"), timeout=2
        )
    except Exception:
        return False
    await conn.close()
    return True


async def _redis_reachable(url: str) -> bool:
    client = Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
    try:
        return bool(await client.ping())
    except Exception:
        return False
    finally:
        await client.aclose()


def _skip_or_fail(reason: str) -> None:
    if _REQUIRE_SERVICES:
        pytest.fail(f"REQUIRE_SERVICES=1 但{reason}")
    pytest.skip(reason)


@pytest.fixture(scope="session")
def database_url() -> str:
    url = _env_database_url()
    if not url:
        _skip_or_fail("未設定 DATABASE_URL，略過需要 PostgreSQL 的測試")
    assert url is not None
    if not asyncio.run(_database_reachable(url)):
        _skip_or_fail("DATABASE_URL 連不上 PostgreSQL，略過需要 PostgreSQL 的測試")
    return url


@pytest.fixture(scope="session")
def redis_url() -> str:
    url = _env_redis_url()
    if not url:
        _skip_or_fail("未設定 REDIS_URL，略過需要 Redis 的測試")
    assert url is not None
    if not asyncio.run(_redis_reachable(url)):
        _skip_or_fail("REDIS_URL 連不上 Redis，略過需要 Redis 的測試")
    return url


def build_settings(
    database_url: str = UNREACHABLE_DATABASE_URL,
    redis_url: str = UNREACHABLE_REDIS_URL,
    **overrides: object,
) -> Settings:
    values: dict[str, object] = {
        "database_url": database_url,
        "redis_url": redis_url,
        "app_env": "test",
        "app_version": "9.9.9-test",
        "health_check_timeout_seconds": 1.0,
    }
    values.update(overrides)
    return Settings.model_validate(values)


ClientFactory = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


@asynccontextmanager
async def _client_for(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


@pytest.fixture
def make_client() -> ClientFactory:
    """建立指定依賴位址的 app 並回傳 HTTP client（含 lifespan 啟動與關閉）。

    可傳入 `configure=callable(app)` 在 app 建立後額外掛測試用路由。
    """

    @asynccontextmanager
    async def factory(
        database_url: str = UNREACHABLE_DATABASE_URL,
        redis_url: str = UNREACHABLE_REDIS_URL,
        configure: Callable[[FastAPI], None] | None = None,
    ) -> AsyncIterator[httpx.AsyncClient]:
        app = create_app(build_settings(database_url, redis_url))
        if configure is not None:
            configure(app)
        async with _client_for(app) as client:
            yield client

    return factory
