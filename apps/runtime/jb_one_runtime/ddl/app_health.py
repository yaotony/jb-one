"""應用層健康（P5-e1 #139）：`GET /runtime/internal/apps/{code}/health?environment=`。

worker 的正式部署在切換 `current_version_id` 之前呼叫它，確認：

1. 應用 schema 存在，且 `schema_meta` 最新一列的版本就是剛套用的版本；
2. 能以**請求角色**（正式 `app_<code>`、測試 `app_<code>_test`）在交易內執行一個唯讀查詢
   （`SELECT` `schema_meta`）——角色、USAGE、預設權限任何一個沒設好都會在這裡失敗。

只用 `runtime` 角色連線（`SET LOCAL ROLE` 請求角色），不碰 `runtime_admin`。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_runtime.contracts import AppHealth, Environment
from jb_one_runtime.db import AppTarget, app_role_connection
from jb_one_runtime.ddl.sql import qualified
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger

logger = get_logger(__name__)

_APP_SQL = text(
    "SELECT id, test_version_id, current_version_id FROM applications WHERE code = :code"
)
_SCHEMA_SQL = text("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = :schema)")


async def app_health(engine: AsyncEngine, code: str, environment: Environment) -> AppHealth:
    try:
        target = AppTarget(code, environment)
    except ValueError:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用") from None
    async with engine.connect() as conn:
        app = (await conn.execute(_APP_SQL, {"code": code})).first()
        if app is None:
            raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用")
        exists = bool(await conn.scalar(_SCHEMA_SQL, {"schema": target.schema}))
    version_id = app.current_version_id if target.is_production else app.test_version_id
    health = AppHealth(
        code=code,
        environment=environment,
        status="not_deployed",
        version_id=version_id,
        schema_ready=False,
        schema_version_id=None,
        schema_version=None,
        dsl_version=None,
        query_ok=False,
        checked_at=datetime.now(UTC),
    )
    if not exists:
        return health
    sql = (
        "SELECT app_version_id, version, dsl_version "  # noqa: S608 - 識別字已驗證
        f"FROM {qualified(target.schema, 'schema_meta')} ORDER BY id DESC LIMIT 1"
    )
    try:
        async with app_role_connection(engine, target) as conn:
            row = (await conn.execute(text(sql))).first()
    except SQLAlchemyError as exc:
        logger.warning(
            "runtime_app_health_query_failed",
            code=code,
            environment=environment,
            error_type=type(exc).__name__,
        )
        return health.model_copy(
            update={"status": "error", "error": f"以請求角色查詢失敗（{type(exc).__name__}）"}
        )
    if row is None:
        return health.model_copy(
            update={"status": "error", "query_ok": True, "error": "schema_meta 沒有任何紀錄"}
        )
    return health.model_copy(
        update={
            "status": "ok",
            "schema_ready": True,
            "query_ok": True,
            "schema_version_id": row.app_version_id,
            "schema_version": int(row.version),
            "dsl_version": row.dsl_version,
        }
    )
