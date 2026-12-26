"""SQLAlchemy 2 async engine 與 session 工廠。

應用啟動時只建立 engine（不連線、不執行 migration）；migration 由
`database/alembic.ini` 以獨立指令執行。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(
    database_url: str,
    *,
    connect_timeout: float = 5.0,
    pool_size: int = 5,
    max_overflow: int = 10,
) -> AsyncEngine:
    """連線池預設與 SQLAlchemy 相同（5＋10）；api 以 `DATABASE_POOL_SIZE` 等環境變數調整。"""
    return create_async_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        connect_args={"timeout": connect_timeout},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def ping_database(engine: AsyncEngine) -> None:
    """執行一個簡單查詢確認資料庫可用；失敗時丟出例外。"""
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency：每個請求一個 AsyncSession。"""
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        yield session
