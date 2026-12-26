"""資料庫連線：`runtime`（讀平台身分資料、進入應用角色）與 `runtime_admin`（部署）兩個 engine。

應用資料一律在「應用角色」底下存取：`app_role_connection` 開交易後以 `set_config(..., true)`
切換成 `app_<code>_test`（等同 `SET LOCAL ROLE`，交易結束自動失效），離開時（含例外）在新的交易
`RESET ROLE` 並 commit，連線池的 `checkin` 事件再做一次 `RESET ROLE`，避免連線帶著應用角色
回到池裡被別的請求拿到。
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import ConnectionPoolEntry

from jb_one_runtime.logging import get_logger

logger = get_logger(__name__)

APP_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


def app_role_name(code: str) -> str:
    """應用代碼 → 測試環境的資料庫角色名稱（同時是 schema 名稱）；代碼格式不合法時丟 ValueError。"""
    if not APP_CODE_RE.fullmatch(code):
        raise ValueError("應用代碼格式不合法")
    return f"app_{code}_test"


def _reset_role_on_checkin(dbapi_connection: Any, connection_record: ConnectionPoolEntry) -> None:
    """連線還回連線池時再做一次 `RESET ROLE`（第二道保證）；失敗就讓連線池丟棄這條連線。"""
    try:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("RESET ROLE")
        finally:
            cursor.close()
        dbapi_connection.commit()
    except Exception:
        logger.warning("runtime_reset_role_on_checkin_failed", exc_info=True)
        try:
            connection_record.invalidate()
        except Exception:
            logger.warning("runtime_invalidate_connection_failed", exc_info=True)


def create_runtime_engine(
    url: str, *, connect_timeout: float, pool_size: int, max_overflow: int
) -> AsyncEngine:
    """`runtime` 角色的 engine；註冊 checkin 的 `RESET ROLE`。"""
    engine = create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        connect_args={"timeout": connect_timeout},
    )
    event.listen(engine.sync_engine, "checkin", _reset_role_on_checkin)
    return engine


def create_admin_engine(url: str, *, connect_timeout: float, pool_size: int) -> AsyncEngine:
    """`runtime_admin` 角色的 engine（部署用）；部署時會 SET ROLE，所以也註冊 checkin 的重設。"""
    engine = create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=0,
        connect_args={"timeout": connect_timeout},
    )
    event.listen(engine.sync_engine, "checkin", _reset_role_on_checkin)
    return engine


async def set_local_role(conn: AsyncConnection, role: str) -> None:
    """交易內切換成應用角色並把 search_path 指到同名 schema（等同 `SET LOCAL ROLE`）。

    用 `set_config(..., true)` 加參數綁定，不把識別字組進 SQL 字串；交易結束自動失效。
    """
    await conn.execute(text("SELECT set_config('role', :role, true)"), {"role": role})
    await conn.execute(text("SELECT set_config('search_path', :path, true)"), {"path": f'"{role}"'})


@asynccontextmanager
async def app_role_connection(engine: AsyncEngine, code: str) -> AsyncIterator[AsyncConnection]:
    """開交易 → `SET LOCAL ROLE "app_<code>_test"`、`SET LOCAL search_path` → yield。

    正常結束 commit、例外 rollback。保證有三層：
    1. 角色用 `set_config(..., true)` 設定，只在這個交易內有效，交易結束（含 rollback）自動失效；
    2. finally 在**新的交易**執行 `RESET ROLE` 並 commit（防止交易內有人下了非 LOCAL 的 SET ROLE）；
    3. 連線池 `checkin` 事件再做一次 `RESET ROLE`。
    任何一步失敗就讓連線池丟棄這條連線。
    """
    role = app_role_name(code)
    async with engine.connect() as conn:
        try:
            async with conn.begin():
                await set_local_role(conn, role)
                yield conn
        finally:
            try:
                await conn.execute(text("RESET ROLE"))
                await conn.commit()
            except Exception:
                # 連線狀態不明：不可還回連線池
                logger.warning("runtime_reset_role_failed", exc_info=True)
                await conn.invalidate()
