"""資料庫連線：`runtime`（讀平台身分資料、進入應用角色）與 `runtime_admin`（部署）兩個 engine。

應用資料一律在「應用角色」底下存取：`app_role_connection` 開交易後以 `set_config(..., true)`
切換成應用的**請求角色**（等同 `SET LOCAL ROLE`，交易結束自動失效），離開時（含例外）在新的交易
`RESET ROLE` 並 commit，連線池的 `checkin` 事件再做一次 `RESET ROLE`，避免連線帶著應用角色
回到池裡被別的請求拿到。

環境與角色（`AppTarget`，ADR-0016、ADR-0020）：

| 環境 | schema | 請求角色（runtime 處理請求） | 擁有者（部署時做 DDL） |
|---|---|---|---|
| test | `app_<code>_test` | `app_<code>_test` | `app_<code>_test`（同一個角色） |
| production | `app_<code>` | `app_<code>`（只有 DML） | `app_<code>_owner` |
| qa | `app_<code>_qa` | `app_<code>_qa`（只有 DML） | `app_<code>_qa_owner` |

QA 環境（P5-b1 #75）只經內部介面使用：每次 QA 執行前重建，角色比照正式環境拆分，權限測試反映的
是正式環境的行為。
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import ConnectionPoolEntry

from jb_one_runtime.contracts import TargetEnvironment
from jb_one_runtime.logging import get_logger

logger = get_logger(__name__)

APP_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
# 正式環境的 schema 是 `app_<code>`：代碼以這些結尾會和別的應用的測試、QA schema 或擁有者角色撞名
# （平台配發的代碼一律以 Project id 的 hex 結尾，實務上不會發生；這裡是最後防線）
_PRODUCTION_RESERVED_SUFFIXES = ("_test", "_owner", "_qa")
_SCHEMA_SUFFIX: dict[TargetEnvironment, str] = {"test": "_test", "production": "", "qa": "_qa"}


@dataclass(frozen=True)
class AppTarget:
    """一個應用在某個環境的資料庫位置；代碼格式不合法時丟 ValueError。"""

    code: str
    environment: TargetEnvironment = "test"

    def __post_init__(self) -> None:
        if not APP_CODE_RE.fullmatch(self.code):
            raise ValueError("應用代碼格式不合法")
        if self.environment not in _SCHEMA_SUFFIX:
            raise ValueError("環境不合法")
        if self.environment == "production" and self.code.endswith(_PRODUCTION_RESERVED_SUFFIXES):
            raise ValueError("以 _test、_owner 或 _qa 結尾的應用代碼不能用於正式環境")

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def is_qa(self) -> bool:
        return self.environment == "qa"

    @property
    def splits_roles(self) -> bool:
        """擁有者與請求角色分開（正式、QA）；測試環境是同一個角色（ADR-0016）。"""
        return self.environment != "test"

    @property
    def schema(self) -> str:
        return f"app_{self.code}{_SCHEMA_SUFFIX[self.environment]}"

    @property
    def request_role(self) -> str:
        """處理請求時 `SET LOCAL ROLE` 的角色（正式與 QA 環境只有 DML 權限）。"""
        return self.schema

    @property
    def owner_role(self) -> str:
        """擁有 schema 與資料表、部署時做 DDL 的角色（測試環境與請求角色是同一個）。"""
        return f"{self.schema}_owner" if self.splits_roles else self.schema


def app_role_name(code: str) -> str:
    """應用代碼 → 測試環境的資料庫角色名稱（同時是 schema 名稱）；代碼格式不合法時丟 ValueError。"""
    return AppTarget(code).schema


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


async def set_local_role(conn: AsyncConnection, role: str, schema: str | None = None) -> None:
    """交易內切換成應用角色並把 search_path 指到 schema（預設與角色同名；等同 `SET LOCAL ROLE`）。

    用 `set_config(..., true)` 加參數綁定，不把識別字組進 SQL 字串；交易結束自動失效。
    """
    await conn.execute(text("SELECT set_config('role', :role, true)"), {"role": role})
    await conn.execute(
        text("SELECT set_config('search_path', :path, true)"), {"path": f'"{schema or role}"'}
    )


@asynccontextmanager
async def app_role_connection(
    engine: AsyncEngine, target: AppTarget
) -> AsyncIterator[AsyncConnection]:
    """開交易 → `SET LOCAL ROLE <請求角色>`、`SET LOCAL search_path <schema>` → yield。

    正常結束 commit、例外 rollback。保證有三層：
    1. 角色用 `set_config(..., true)` 設定，只在這個交易內有效，交易結束（含 rollback）自動失效；
    2. finally 在**新的交易**執行 `RESET ROLE` 並 commit（防止交易內有人下了非 LOCAL 的 SET ROLE）；
    3. 連線池 `checkin` 事件再做一次 `RESET ROLE`。
    任何一步失敗就讓連線池丟棄這條連線。
    """
    async with engine.connect() as conn:
        try:
            async with conn.begin():
                await set_local_role(conn, target.request_role, target.schema)
                yield conn
        finally:
            try:
                await conn.execute(text("RESET ROLE"))
                await conn.commit()
            except Exception:
                # 連線狀態不明：不可還回連線池
                logger.warning("runtime_reset_role_failed", exc_info=True)
                await conn.invalidate()
