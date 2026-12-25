"""Alembic 執行環境。只由獨立指令呼叫，應用程式啟動時不執行。"""

import asyncio

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import DatabaseSettings
from app.core.logging import configure_logging
from app.models import Base

configure_logging("INFO")
database_url = DatabaseSettings().database_url.get_secret_value()


def run_offline() -> None:
    """只輸出 SQL，不連線（alembic upgrade head --sql）。"""
    context.configure(
        url=database_url,
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(database_url, poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
