import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.main import create_app

# 1 號 port 沒有服務，連線會立刻被拒絕
UNREACHABLE_DATABASE_URL = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"
UNREACHABLE_REDIS_URL = "redis://127.0.0.1:1/0"


def _service_url(name: str) -> str:
    url = os.environ.get(name)
    if url:
        return url
    if os.environ.get("CI"):
        # CI 少設定時要失敗，不能靜靜跳過整合測試
        pytest.fail(f"CI 必須設定 {name}")
    pytest.skip(f"未設定 {name}")


@pytest.fixture
def redis_url() -> str:
    return _service_url("TEST_REDIS_URL")


@pytest.fixture
async def database_url() -> AsyncIterator[str]:
    """每個測試一個全新的空資料庫，結束後刪除。"""
    server_url = make_url(_service_url("TEST_DATABASE_URL"))
    name = f"test_{uuid4().hex}"
    engine = create_async_engine(server_url, isolation_level="AUTOCOMMIT")
    async with engine.connect() as connection:
        await connection.execute(text(f"CREATE DATABASE {name}"))
    try:
        yield server_url.set(database=name).render_as_string(hide_password=False)
    finally:
        async with engine.connect() as connection:
            await connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        await engine.dispose()


def make_app(
    database_url: str = UNREACHABLE_DATABASE_URL, redis_url: str = UNREACHABLE_REDIS_URL
) -> FastAPI:
    return create_app(
        Settings(
            app_env="test",
            database_url=SecretStr(database_url),
            redis_url=SecretStr(redis_url),
        )
    )


@asynccontextmanager
async def http_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """走完整的啟動與關閉流程，再以 HTTP client 發請求。"""
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client
