"""QA schema 的重建與刪除（P5-b1 #75）。

`app_<code>_qa` 每次 QA 執行前重建：一個 `runtime_admin` 交易內，以 advisory lock
（`jb-one:deploy:<application_id>:qa`）序列化同一個應用的 QA 環境，然後

1. 刪除舊的：schema 存在就切成擁有者 `app_<code>_qa_owner` `DROP SCHEMA ... CASCADE`，再
   `DROP ROLE` 請求角色 `app_<code>_qa` 與擁有者；
2. 重建：角色模型比照正式環境（ADR-0020）——擁有者只 GRANT 給 runtime_admin（做 DDL），只有 DML
   的請求角色只 GRANT 給 runtime（處理請求），所以權限測試反映的是正式環境的行為；
3. 以擁有者套用該版 DSL（全新的 schema，沒有 ADR-0015 的加法限制）、寫一列 `schema_meta`。

測試環境 `app_<code>_test` 與正式環境 `app_<code>` 完全不碰（ADR-0004）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import asyncpg
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from jb_one_dsl import ApplicationDsl, DslValidationError, load_dsl
from jb_one_runtime.contracts import QaPrepareRequest, QaPrepareResult, QaTeardownResult
from jb_one_runtime.db import AppTarget, set_local_role
from jb_one_runtime.ddl.deployer import apply_operations, bootstrap_operations, run_script
from jb_one_runtime.ddl.planner import plan
from jb_one_runtime.ddl.sql import quote
from jb_one_runtime.ddl.types import Physical
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.qa import registry
from jb_one_runtime.qa.state import QaSession
from jb_one_runtime.settings import RuntimeSettings

logger = get_logger(__name__)

_VERSION_SQL = text(
    "SELECT a.id AS application_id, a.name, v.version, v.dsl, v.dsl_version "
    "FROM app_versions v JOIN applications a ON a.id = v.application_id "
    "WHERE v.id = :vid AND a.code = :code"
)


class _EmptyProbe:
    """全新的 schema 沒有任何資料（planner 在沒有現況時不會用到，這裡只是滿足介面）。"""

    async def row_count(self, table: str) -> int:
        return 0

    async def values_in_use(self, table: str, column: str, values: Sequence[str]) -> bool:
        return False

    async def has_duplicates(self, table: str, columns: Sequence[str]) -> bool:
        return False


def qa_target(code: str) -> AppTarget:
    try:
        return AppTarget(code, "qa")
    except ValueError:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用") from None


async def _lock(conn: AsyncConnection, settings: RuntimeSettings, application_key: str) -> None:
    timeout = settings.runtime_deploy_statement_timeout_seconds
    await conn.execute(
        text("SELECT set_config('statement_timeout', :value, true)"), {"value": f"{timeout}s"}
    )
    await conn.execute(text("SELECT set_config('lock_timeout', '10s', true)"))
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"jb-one:deploy:{application_key}:qa"},
    )


async def _drop(conn: AsyncConnection, target: AppTarget) -> bool:
    """刪除 QA schema 與兩個角色；回傳原本是否存在任何一個。"""
    schema_exists = bool(
        await conn.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = :schema)"),
            {"schema": target.schema},
        )
    )
    roles = set(
        (
            await conn.scalars(
                text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
                {"names": [target.request_role, target.owner_role]},
            )
        ).all()
    )
    if schema_exists:
        # schema 的擁有者是 QA 擁有者角色：切成它才能 DROP（runtime_admin 不是 superuser）
        await set_local_role(conn, target.owner_role, target.schema)
        await run_script(conn, f"DROP SCHEMA {quote(target.schema)} CASCADE")
        await conn.execute(text("RESET ROLE"))
    for role in (target.request_role, target.owner_role):
        if role in roles:
            await run_script(conn, f"DROP ROLE IF EXISTS {quote(role)}")
    return schema_exists or bool(roles)


async def prepare_qa(
    *,
    admin_engine: AsyncEngine,
    runtime_engine: AsyncEngine,
    redis: Redis,
    settings: RuntimeSettings,
    code: str,
    payload: QaPrepareRequest,
) -> QaPrepareResult:
    target = qa_target(code)
    async with runtime_engine.connect() as conn:
        row = (await conn.execute(_VERSION_SQL, {"vid": payload.version_id, "code": code})).first()
    if row is None:
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這個版本，或它不屬於這個應用")
    try:
        dsl: ApplicationDsl = load_dsl(row.dsl)
    except DslValidationError as exc:
        raise RuntimeAppError(
            422,
            ErrorCode.DSL_INVALID,
            "Application DSL 驗證失敗",
            [{"path": i.path, "code": i.code, "message": i.message} for i in exc.issues],
        ) from None
    declared = {role.code for role in dsl.roles}
    unknown = sorted({r for u in payload.fixtures.users for r in u.app_roles} - declared)
    if unknown:
        raise RuntimeAppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "身分夾具引用了 DSL 沒有宣告的應用角色",
            [
                {"field": "fixtures.users.app_roles", "code": "unknown_role", "message": r}
                for r in unknown
            ],
        )

    plan_result = await plan(
        dsl,
        None,
        Physical(),
        schema=target.schema,
        is_rollback=False,
        probe=_EmptyProbe(),
        production=True,
    )
    operations = [*bootstrap_operations(target), *plan_result.operations]
    application_id: uuid.UUID = row.application_id
    try:
        async with admin_engine.connect() as conn:
            transaction = await conn.begin()
            try:
                await _lock(conn, settings, str(application_id))
                await _drop(conn, target)
                await apply_operations(
                    conn,
                    app_version_id=payload.version_id,
                    deployment_id=None,
                    target=target,
                    version=int(row.version),
                    dsl=dsl,
                    first_deploy=True,
                    plan_result=plan_result,
                    operations=operations,
                )
            except BaseException:
                await transaction.rollback()
                raise
            await transaction.commit()
    except (SQLAlchemyError, asyncpg.PostgresError):
        logger.exception("runtime_qa_prepare_database_error", code=code)
        raise RuntimeAppError(
            500, ErrorCode.INTERNAL_ERROR, "建立 QA 環境時資料庫發生錯誤，變更已全部取消"
        ) from None

    prepared_at = datetime.now(UTC)
    session = QaSession(
        run_id=payload.run_id,
        application_id=application_id,
        code=code,
        name=str(row.name),
        version_id=payload.version_id,
        version=int(row.version),
        dsl_version=str(row.dsl_version),
        fixtures=payload.fixtures,
        prepared_at=prepared_at,
    )
    await registry.save(redis, session, settings.qa_session_ttl_seconds)
    logger.info(
        "runtime_qa_prepared",
        code=code,
        run_id=str(payload.run_id),
        version=int(row.version),
        operations=len(operations),
    )
    return QaPrepareResult(
        code=code,
        schema_name=target.schema,
        run_id=payload.run_id,
        version_id=payload.version_id,
        version=int(row.version),
        operations=len(operations),
        departments=len(payload.fixtures.departments),
        users=len(payload.fixtures.users),
        prepared_at=prepared_at,
    )


async def teardown_qa(
    *,
    admin_engine: AsyncEngine,
    runtime_engine: AsyncEngine,
    redis: Redis,
    settings: RuntimeSettings,
    code: str,
) -> QaTeardownResult:
    """刪除 QA schema、角色與登記；`QA_KEEP_SCHEMA=true` 時全部保留到下一次 prepare。"""
    target = qa_target(code)
    if settings.qa_keep_schema:
        logger.info("runtime_qa_teardown_kept", code=code)
        return QaTeardownResult(code=code, dropped=False, kept=True)
    await registry.delete(redis, code)
    async with runtime_engine.connect() as conn:
        application_id = await conn.scalar(
            text("SELECT id FROM applications WHERE code = :code"), {"code": code}
        )
    # 和 prepare 同一把鎖（應用不存在時退回以代碼為 key）
    lock_key = str(application_id) if application_id is not None else f"code:{code}"
    try:
        async with admin_engine.connect() as conn:
            transaction = await conn.begin()
            try:
                await _lock(conn, settings, lock_key)
                dropped = await _drop(conn, target)
            except BaseException:
                await transaction.rollback()
                raise
            await transaction.commit()
    except (SQLAlchemyError, asyncpg.PostgresError):
        logger.exception("runtime_qa_teardown_database_error", code=code)
        raise RuntimeAppError(
            500, ErrorCode.INTERNAL_ERROR, "刪除 QA 環境時資料庫發生錯誤"
        ) from None
    logger.info("runtime_qa_teardown", code=code, dropped=dropped)
    return QaTeardownResult(code=code, dropped=dropped, kept=False)
