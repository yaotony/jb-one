"""重設測試資料：清空應用 schema 內所有資料表的資料，保留資料表結構與 `schema_meta`。

在應用角色底下（`app_role_connection`）執行；列出 schema 內除 `schema_meta` 以外所有資料表
（包含被移除但保留的實體表）、逐表計數後一次清空（含 identity 序列重設與連動的表）。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_runtime.contracts import ResetResult, ResetTable
from jb_one_runtime.db import AppTarget, app_role_connection
from jb_one_runtime.ddl.sql import qualified, truncate_sql
from jb_one_runtime.errors import ErrorCode, RuntimeAppError


async def schema_exists(engine: AsyncEngine, schema: str) -> bool:
    async with engine.connect() as conn:
        return bool(
            await conn.scalar(
                text("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = :schema)"),
                {"schema": schema},
            )
        )


async def application_exists(engine: AsyncEngine, code: str) -> bool:
    async with engine.connect() as conn:
        found = await conn.scalar(
            text("SELECT id FROM applications WHERE code = :code"), {"code": code}
        )
    return found is not None


async def reset_test_data(engine: AsyncEngine, code: str) -> ResetResult:
    try:
        target = AppTarget(code, "test")  # 只有測試環境可以重設（正式環境沒有這條退路，ADR-0020）
    except ValueError:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用") from None
    if not await application_exists(engine, code):
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用")
    schema = target.schema
    if not await schema_exists(engine, schema):
        raise RuntimeAppError(409, ErrorCode.APP_NOT_DEPLOYED, "這個應用還沒有部署到測試環境")

    async with app_role_connection(engine, target) as conn:
        names = (
            await conn.scalars(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = :schema AND tablename <> 'schema_meta' ORDER BY tablename"
                ),
                {"schema": schema},
            )
        ).all()
        tables: list[ResetTable] = []
        for name in names:
            count_sql = f"SELECT count(*) FROM {qualified(schema, name)}"  # noqa: S608
            rows = int(await conn.scalar(text(count_sql)) or 0)
            tables.append(ResetTable(name=name, rows_deleted=rows))
        if names:
            await conn.execute(text(truncate_sql(schema, names)))
    return ResetResult(
        tables=tables,
        rows_deleted_total=sum(table.rows_deleted for table in tables),
        reset_at=datetime.now(UTC),
    )
