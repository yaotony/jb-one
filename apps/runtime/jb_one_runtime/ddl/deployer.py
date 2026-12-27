"""執行部署：把某個應用版本的 DSL 套用到該應用某個環境的資料庫 schema。

環境（`DeployRequest.environment`，預設 `test`）決定 schema 與角色（`db.AppTarget`）：
測試 `app_<code>_test`（ADR-0015、ADR-0016）；正式 `app_<code>`，擁有者 `app_<code>_owner`、
請求角色 `app_<code>`（ADR-0020，規劃規則見 `planner`）。

整個部署是 `runtime_admin` 的**一個交易**，用 advisory lock 讓同一個應用同一個環境一次只有一個部署：

1. `runtime` 角色讀 `applications.code` 與 `app_versions`，`load_dsl` 驗證。
2. 取鎖、設定 `statement_timeout`／`lock_timeout`。
3. 讀目前狀態：schema 不存在＝首次部署；存在就 `SET LOCAL ROLE <擁有者>` 讀 `schema_meta` 最新一列。
4. 同版本重跑 → `noop`（什麼都不寫）。
5. `planner.plan` 規劃（資料檢查在擁有者角色底下執行）；有破壞性變更 → `rejected`、整個 rollback；
   `dry_run` → `planned`、rollback。
6. 套用：首次部署先以 runtime_admin 建立角色與 schema（schema 與表的擁有者是擁有者角色）；
   正式環境另外以擁有者身分授權請求角色（schema USAGE、預設權限讓之後建的表自動有 DML）。
   之後切換成擁有者建固定表、執行所有操作、寫一列 `schema_meta`，commit。
   操作的 SQL 全部記在 `schema_meta.ddl`。

資料庫錯誤一律整個 rollback 並回 500。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import asyncpg
from sqlalchemy import ARRAY, String, bindparam, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from jb_one_dsl import ApplicationDsl, DslValidationError, load_dsl
from jb_one_runtime.contracts import DeployOperation, DeployRequest, DeployResult
from jb_one_runtime.db import AppTarget, set_local_role
from jb_one_runtime.ddl.fixed_tables import (
    RUNTIME_SCHEMA_VERSION,
    fixed_table_operations,
    upgrade_operations,
)
from jb_one_runtime.ddl.planner import PlanResult, plan
from jb_one_runtime.ddl.sql import (
    create_owner_role_script,
    create_request_role_script,
    create_role_script,
    create_schema_sql,
    grant_request_privileges_sql,
    qualified,
    quote,
    revoke_schema_meta_writes_sql,
)
from jb_one_runtime.ddl.types import Physical
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.logging import get_logger
from jb_one_runtime.settings import RuntimeSettings

logger = get_logger(__name__)

_BOOTSTRAP_KINDS = ("create_role", "create_schema")


class SqlProbe:
    """`DataProbe` 的實作：在目前連線（已是應用角色）查應用 schema 的資料表。"""

    def __init__(self, conn: AsyncConnection, schema: str) -> None:
        self._conn = conn
        self._schema = schema

    async def row_count(self, table: str) -> int:
        sql = f"SELECT count(*) FROM {qualified(self._schema, table)}"  # noqa: S608 - 識別字已驗證
        return int(await self._conn.scalar(text(sql)) or 0)

    async def values_in_use(self, table: str, column: str, values: Sequence[str]) -> bool:
        sql = text(
            f"SELECT EXISTS (SELECT 1 FROM {qualified(self._schema, table)} "  # noqa: S608
            f"WHERE {quote(column)} = ANY(:values))"
        ).bindparams(bindparam("values", type_=ARRAY(String())))
        return bool(await self._conn.scalar(sql, {"values": list(values)}))

    async def has_duplicates(self, table: str, columns: Sequence[str]) -> bool:
        quoted = ", ".join(quote(column) for column in columns)
        not_null = " AND ".join(f"{quote(column)} IS NOT NULL" for column in columns)
        sql = (
            f"SELECT EXISTS (SELECT 1 FROM {qualified(self._schema, table)} "  # noqa: S608
            f'WHERE "deleted_at" IS NULL AND {not_null} GROUP BY {quoted} HAVING count(*) > 1)'
        )
        return bool(await self._conn.scalar(text(sql)))


async def run_script(conn: AsyncConnection, sql: str) -> None:
    """執行一段可能含多個陳述句的 DDL（沒有參數）。沿用同一條連線與交易。"""
    raw = await conn.get_raw_connection()
    await raw.driver_connection.execute(sql)  # type: ignore[union-attr]


def _issues(error: DslValidationError) -> list[dict[str, str]]:
    return [
        {"path": issue.path, "code": issue.code, "message": issue.message} for issue in error.issues
    ]


async def _load_version(
    engine: AsyncEngine, request: DeployRequest
) -> tuple[str, int, ApplicationDsl]:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT a.code, v.version, v.dsl FROM app_versions v "
                    "JOIN applications a ON a.id = v.application_id "
                    "WHERE v.id = :vid AND a.id = :aid"
                ),
                {"vid": request.app_version_id, "aid": request.application_id},
            )
        ).first()
    if row is None:
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這個版本，或它不屬於這個應用")
    try:
        dsl = load_dsl(row.dsl)
    except DslValidationError as exc:
        raise RuntimeAppError(
            422, ErrorCode.DSL_INVALID, "Application DSL 驗證失敗", _issues(exc)
        ) from None
    return str(row.code), int(row.version), dsl


class _Current:
    """目前測試環境的狀態（來自 `schema_meta` 最新一列）。"""

    def __init__(
        self,
        app_version_id: uuid.UUID | None = None,
        version: int | None = None,
        dsl: ApplicationDsl | None = None,
        physical: Physical | None = None,
        runtime_schema_version: int = RUNTIME_SCHEMA_VERSION,
    ) -> None:
        self.app_version_id = app_version_id
        self.version = version
        self.dsl = dsl
        self.physical = physical or Physical()
        self.runtime_schema_version = runtime_schema_version


async def _read_current(conn: AsyncConnection, schema: str) -> _Current:
    sql = (
        "SELECT app_version_id, version, dsl, physical, runtime_schema_version "  # noqa: S608
        f"FROM {qualified(schema, 'schema_meta')} ORDER BY id DESC LIMIT 1"
    )
    row = (await conn.execute(text(sql))).first()
    if row is None:
        return _Current()
    return _Current(
        app_version_id=row.app_version_id,
        version=int(row.version),
        dsl=load_dsl(row.dsl),
        physical=Physical.model_validate(row.physical),
        runtime_schema_version=int(row.runtime_schema_version),
    )


def _result(
    status: Literal["applied", "noop", "planned", "rejected"],
    request: DeployRequest,
    current: _Current,
    is_rollback: bool,
    plan_result: PlanResult | None = None,
    operations: list[DeployOperation] | None = None,
    applied_at: datetime | None = None,
) -> DeployResult:
    return DeployResult(
        status=status,
        environment=request.environment,
        app_version_id=request.app_version_id,
        from_app_version_id=current.app_version_id,
        is_rollback=is_rollback,
        operations=operations or [],
        destructive=plan_result.destructive if plan_result else [],
        retained=plan_result.retained if plan_result else [],
        applied_at=applied_at,
    )


async def _insert_schema_meta(
    conn: AsyncConnection,
    schema: str,
    *,
    app_version_id: uuid.UUID,
    deployment_id: uuid.UUID | None,
    version: int,
    dsl_json: dict[str, Any],
    dsl_version: str,
    physical: Physical,
    operations: list[DeployOperation],
) -> None:
    await conn.execute(
        text(
            f"INSERT INTO {qualified(schema, 'schema_meta')} "  # noqa: S608 - 識別字已驗證
            "(app_version_id, version, dsl_version, dsl, physical, ddl, "
            "runtime_schema_version, deployment_id) "
            "VALUES (:vid, :version, :dsl_version, CAST(:dsl AS jsonb), CAST(:physical AS jsonb), "
            "CAST(:ddl AS jsonb), :rsv, :did)"
        ),
        {
            "vid": app_version_id,
            "version": version,
            "dsl_version": dsl_version,
            "dsl": json.dumps(dsl_json, ensure_ascii=False),
            "physical": json.dumps(physical.model_dump(mode="json"), ensure_ascii=False),
            "ddl": json.dumps([op.sql for op in operations], ensure_ascii=False),
            "rsv": RUNTIME_SCHEMA_VERSION,
            "did": deployment_id,
        },
    )


async def deploy(
    *,
    admin_engine: AsyncEngine,
    runtime_engine: AsyncEngine,
    settings: RuntimeSettings,
    request: DeployRequest,
) -> DeployResult:
    code, version, dsl = await _load_version(runtime_engine, request)
    try:
        target = AppTarget(code, request.environment)
    except ValueError as exc:
        raise RuntimeAppError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from None

    try:
        async with admin_engine.connect() as conn:
            transaction = await conn.begin()
            try:
                result = await _deploy_in_transaction(
                    conn,
                    settings=settings,
                    request=request,
                    target=target,
                    version=version,
                    dsl=dsl,
                )
            except BaseException:
                await transaction.rollback()
                raise
            if result.status == "applied":
                await transaction.commit()
            else:
                await transaction.rollback()
            return result
    except (SQLAlchemyError, asyncpg.PostgresError):
        logger.exception(
            "runtime_deploy_database_error",
            application_id=str(request.application_id),
            environment=request.environment,
        )
        raise RuntimeAppError(
            500, ErrorCode.INTERNAL_ERROR, "部署時資料庫發生錯誤，變更已全部取消"
        ) from None


async def _deploy_in_transaction(
    conn: AsyncConnection,
    *,
    settings: RuntimeSettings,
    request: DeployRequest,
    target: AppTarget,
    version: int,
    dsl: ApplicationDsl,
) -> DeployResult:
    schema, owner = target.schema, target.owner_role
    timeout = settings.runtime_deploy_statement_timeout_seconds
    await conn.execute(
        text("SELECT set_config('statement_timeout', :value, true)"), {"value": f"{timeout}s"}
    )
    await conn.execute(text("SELECT set_config('lock_timeout', '10s', true)"))
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        # 測試環境沿用 P3 的 key；正式環境另一把鎖（兩個環境的 schema 互不相干，可以同時部署）
        {
            "key": f"jb-one:deploy:{request.application_id}:production"
            if target.is_production
            else f"jb-one:deploy:{request.application_id}"
        },
    )

    first_deploy = not await conn.scalar(
        text("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = :schema)"),
        {"schema": schema},
    )
    current = _Current()
    if not first_deploy:
        await set_local_role(conn, owner, schema)
        current = await _read_current(conn, schema)
        await conn.execute(text("RESET ROLE"))

    # 固定表比這一版 runtime 舊（例如 #84 之前部署的 schema）：同版本重跑也要補上欄位
    upgrades = (
        upgrade_operations(schema, current.runtime_schema_version)
        if not first_deploy and current.runtime_schema_version < RUNTIME_SCHEMA_VERSION
        else []
    )
    if current.app_version_id == request.app_version_id and not upgrades:
        return _result("planned" if request.dry_run else "noop", request, current, False)

    is_rollback = current.version is not None and version < current.version
    if not first_deploy:
        await set_local_role(conn, owner, schema)
    plan_result = await plan(
        dsl,
        current.dsl,
        current.physical,
        schema=schema,
        is_rollback=is_rollback,
        probe=SqlProbe(conn, schema),
        production=target.is_production,
    )
    if not first_deploy:
        await conn.execute(text("RESET ROLE"))
    operations = [*upgrades, *plan_result.operations]
    if first_deploy:
        operations = [*bootstrap_operations(target), *operations]

    if plan_result.destructive:
        return _result("rejected", request, current, is_rollback, plan_result, operations)
    if request.dry_run:
        return _result("planned", request, current, is_rollback, plan_result, operations)

    await apply_operations(
        conn,
        app_version_id=request.app_version_id,
        deployment_id=request.deployment_id,
        target=target,
        version=version,
        dsl=dsl,
        first_deploy=first_deploy,
        plan_result=plan_result,
        operations=operations,
    )
    return _result(
        "applied",
        request,
        current,
        is_rollback,
        plan_result,
        operations,
        applied_at=datetime.now(UTC),
    )


def bootstrap_operations(target: AppTarget) -> list[DeployOperation]:
    """首次部署：角色、schema、（正式與 QA 環境）請求角色的授權、固定表。"""
    schema, owner = target.schema, target.owner_role
    if not target.splits_roles:
        return [
            DeployOperation(kind="create_role", target=owner, sql=create_role_script(owner)),
            DeployOperation(
                kind="create_schema", target=schema, sql=create_schema_sql(schema, owner)
            ),
            *fixed_table_operations(schema),
        ]
    request_role = target.request_role
    return [
        DeployOperation(kind="create_role", target=owner, sql=create_owner_role_script(owner)),
        DeployOperation(
            kind="create_role",
            target=request_role,
            sql=create_request_role_script(request_role),
        ),
        DeployOperation(kind="create_schema", target=schema, sql=create_schema_sql(schema, owner)),
        DeployOperation(
            kind="grant_privileges",
            target=request_role,
            sql=grant_request_privileges_sql(schema, owner, request_role),
        ),
        *fixed_table_operations(schema),
        DeployOperation(
            kind="grant_privileges",
            target=f"{schema}.schema_meta",
            sql=revoke_schema_meta_writes_sql(schema, request_role),
        ),
    ]


async def apply_operations(
    conn: AsyncConnection,
    *,
    app_version_id: uuid.UUID,
    deployment_id: uuid.UUID | None,
    target: AppTarget,
    version: int,
    dsl: ApplicationDsl,
    first_deploy: bool,
    plan_result: PlanResult,
    operations: list[DeployOperation],
) -> None:
    if first_deploy:
        # 以 runtime_admin 建立角色與 schema（schema 的擁有者是擁有者角色），之後才切換成擁有者
        for operation in operations:
            if operation.kind in _BOOTSTRAP_KINDS:
                await run_script(conn, operation.sql)
    # 之後的授權、DDL 與 schema_meta 都在擁有者角色底下執行（表的擁有者是它）
    await set_local_role(conn, target.owner_role, target.schema)
    for operation in operations:
        if operation.kind not in _BOOTSTRAP_KINDS:
            await run_script(conn, operation.sql)
    await _insert_schema_meta(
        conn,
        target.schema,
        app_version_id=app_version_id,
        deployment_id=deployment_id,
        version=version,
        dsl_json=dsl.to_json(),
        dsl_version=dsl.dsl_version,
        physical=plan_result.new_physical,
        operations=operations,
    )
    await conn.execute(text("RESET ROLE"))
