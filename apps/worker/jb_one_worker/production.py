"""應用正式環境的部署與回復（P5-e1 #139；ADR-0008、ADR-0020）。

**AI 不能部署正式環境**（ADR-0008、規格 12.2 第 9 條）：`deploy_production` 只由發布申請核准後的
worker 任務呼叫（`production_release.run_release`，P5-e2 #77），`rollback_production` 由觀察期回復
（P7-h）、測試與 smoke 呼叫；它們在呼叫端的程序內直接執行（同 `release_runtime` 的做法，
不排隊等自己），呼叫端要有部署任務的設定（`RUNTIME_INTERNAL_*`、`SECRETS_ENCRYPTION_KEY` 等，
見 `deploy_runtime`）。正式環境的手動回復（P5-e2）由 api 以使用者 token 呼叫
`create_production_rollback` 建立 queued 的回復部署，再交給 worker 任務
（`release_tasks.run_production_rollback`）執行。

`deploy_production` 的步驟：

1. 鎖：鎖住應用那一列；同一個應用已有 queued／running 的正式部署 → `AppError(409,
   DEPLOYMENT_IN_PROGRESS)`（另有部分唯一索引保證）。同應用還在「等待正式環境憑證」的舊正式部署
   改成 failed（被取代）。
2. 檢查：目標版本有程式碼服務自帶 migration（或版本建立時無法確認）→ 部署直接 `failed`
   （`SERVICE_MIGRATION_UNSUPPORTED`），不備份、不碰 schema、不啟動 container。
3. 交給 `deploy_flow.execute_deployment`（部署紀錄 `environment=production`）：
   - 等待憑證：缺正式環境的 `app_secrets` → `waiting_secrets`（補齊後由 api 重新排入）；
   - 前置步驟 `AppBackupStep`：派到 ops 佇列 `pg_dump` 應用的正式 schema，路徑寫進
     `backup_path`；失敗 → `APP_BACKUP_FAILED`，runtime 完全沒被呼叫；第一次發布（schema 還不存在）
     略過；回復（`rollback_from` 非 NULL）另有 `RuntimeDryRunStep`，先 dry-run 確認不會被擋；
   - runtime 以 `environment=production` 套用 schema（ADR-0020 的規則）；被擋 → failed 並寫計畫；
   - `ServicesDeployStep`：正式環境的容器名稱、憑證、簽章金鑰、schema；
   - `ProductionHealthStep`：runtime 的應用健康（`PROD_HEALTH_CHECK_RETRIES` 次、每次
     `PROD_HEALTH_CHECK_TIMEOUT_SECONDS`）；各服務的 health_path 由服務步驟以同樣的次數與逾時檢查；
   - 全部通過 → 切換 `current_version_id`、`status=published`、第一次寫 `published_at`，
     清理不在新版名單上的正式容器。
4. schema 套用之後任何一步失敗 → `auto_rollback`：`current_version_id` 不動，建立一筆
   `triggered_by=auto_rollback`、`rollback_from`＝失敗版本、`rollback_reason`＝失敗碼與摘要的
   部署並立即執行（上一版的容器還在跑就沿用）；第一次發布沒有上一版時只標失敗並移除這次啟動的
   正式容器。這是**部署當下**的回復；發布後觀察期的回復由 P7-h 呼叫 `rollback_production`。

發布後的觀察期（P7-h #60，`jb_one_worker.observation`）在健康檢查連續失敗時呼叫
`rollback_production(..., triggered_by="maintenance")`；它與部署的健康檢查共用 `fetch_app_health`。

`rollback_production`＝`create_production_rollback`（檢查並建立 queued 的回復部署）＋在這個程序內
執行：目標必須曾經在正式環境部署成功過、不能是目前的正式版本；同樣先備份、再 dry-run、再套用與
切換。稽核：`application.production_deployed`／
`application.production_rolled_back`（觸發來源、版本、備份路徑、原因；由 `DeploymentRunner` 寫）。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final

import httpx
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import Application, AppVersion, Deployment
from app.models.application import DEPLOYMENT_TRIGGERS
from app.schemas.common import ErrorCode
from app.services.deployments import log_entry, supersede_waiting
from app.services.release_gates import services_with_own_migrations
from jb_one_runtime.contracts import (
    APP_HEALTH_PATH_TEMPLATE,
    AppHealth,
    DeployRequest,
)
from jb_one_runtime.db import AppTarget
from jb_one_worker.backups.app_schema import AppBackupJob, result_key
from jb_one_worker.deploy_flow import (
    ROLLED_BACK,
    DeployOutcome,
    emit_event,
    execute_deployment,
    rollback_reason,
    write_audit,
)
from jb_one_worker.deploy_runtime import DeployResources, open_deploy_resources
from jb_one_worker.deploys import (
    FAILED,
    REJECTED,
    DeployContext,
    DeployStep,
    DeployStepError,
    DispatchAndPollStep,
    RuntimeCallError,
    StepPoll,
    call_runtime_deploy,
    runtime_headers,
)
from jb_one_worker.service_deploy_step import ServicesDeployStep

logger = get_logger(__name__)

PRODUCTION: Final = "production"
IN_PROGRESS_STATUSES = ("queued", "running")
SERVICE_MIGRATION_UNSUPPORTED = ErrorCode.SERVICE_MIGRATION_UNSUPPORTED
APP_BACKUP_FAILED = "APP_BACKUP_FAILED"
APP_HEALTH_CHECK_FAILED = "APP_HEALTH_CHECK_FAILED"
_IN_PROGRESS = "這個應用有正式部署正在進行，請等它完成"


# ---- 版本檢查 ----

# `services_with_own_migrations`（自帶 migration 的服務）在 `app.services.release_gates`：
# 發布閘門（api）與這裡用同一個判斷。


# ---- 建立部署 ----


async def _lock_application(session: AsyncSession, application_id: uuid.UUID) -> Application:
    application = await session.scalar(
        select(Application)
        .where(Application.id == application_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if application is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個應用")
    running = await session.scalar(
        select(Deployment.id)
        .where(
            Deployment.application_id == application_id,
            Deployment.environment == PRODUCTION,
            Deployment.status.in_(IN_PROGRESS_STATUSES),
        )
        .limit(1)
    )
    if running is not None:
        raise AppError(409, ErrorCode.DEPLOYMENT_IN_PROGRESS, _IN_PROGRESS)
    return application


async def _version_of(
    session: AsyncSession, application_id: uuid.UUID, version_id: uuid.UUID
) -> AppVersion:
    version = await session.get(AppVersion, version_id)
    if version is None or version.application_id != application_id:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "找不到這個版本，或它不屬於這個應用",
            details=[{"field": "app_version_id", "message": "找不到這個版本，或它不屬於這個應用"}],
        )
    if version.status == "rejected":
        raise AppError(409, ErrorCode.CONFLICT, "已退回的版本不能部署到正式環境")
    return version


def _check_trigger(triggered_by: str) -> None:
    if triggered_by not in DEPLOYMENT_TRIGGERS:
        raise ValueError(f"triggered_by 必須是 {DEPLOYMENT_TRIGGERS} 之一")


async def _commit_new(session: AsyncSession, deployment: Deployment) -> None:
    session.add(deployment)
    try:
        await session.commit()
    except IntegrityError:
        # 部分唯一索引：另一個程序同時建立了正式部署
        await session.rollback()
        raise AppError(409, ErrorCode.DEPLOYMENT_IN_PROGRESS, _IN_PROGRESS) from None


async def _run(deployment_id: uuid.UUID) -> None:
    async with open_deploy_resources() as resources:
        await execute_deployment(resources, deployment_id)


async def _reload(session: AsyncSession, deployment_id: uuid.UUID) -> Deployment:
    deployment = await session.get(Deployment, deployment_id, populate_existing=True)
    assert deployment is not None  # noqa: S101 - 剛建立，FK CASCADE 之外不會消失
    return deployment


async def deploy_production(
    session: AsyncSession,
    application_id: uuid.UUID,
    version_id: uuid.UUID,
    *,
    triggered_by: str,
    release_request_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
) -> Deployment:
    """把一個版本部署到正式環境並在這個程序內執行完；回傳（重新讀取的）部署紀錄。

    錯誤：應用不存在 404、版本不屬於應用 422、已退回的版本 409、已有正式部署進行中 409
    （`AppError`，呼叫端轉成自己的回應）。其餘失敗都記在部署紀錄（`status`、`log`、`plan`）。
    """
    _check_trigger(triggered_by)
    await _lock_application(session, application_id)
    version = await _version_of(session, application_id, version_id)
    await supersede_waiting(session, application_id, PRODUCTION)
    blocked = services_with_own_migrations(version.services)
    now = datetime.now(UTC)
    # commit 之後不再讀 ORM 屬性（呼叫端的 session 可能是 expire_on_commit=True）
    deployment_id, version_number = uuid.uuid4(), version.version
    deployment = Deployment(
        id=deployment_id,
        application_id=application_id,
        app_version_id=version.id,
        environment=PRODUCTION,
        status="queued",
        triggered_by=triggered_by,
        deployed_by=actor_id,
        release_request_id=release_request_id,
        log=[log_entry("info", "queued", f"開始部署 v{version.version} 到正式環境")],
    )
    if blocked:
        message = (
            f"服務 {'、'.join(blocked)} 自帶資料庫 migration（或版本建立時無法確認），"
            "服務 migration 機制完成前不能部署到正式環境；沒有做任何變更"
        )
        deployment.status = FAILED
        deployment.completed_at = now
        deployment.log = [
            *deployment.log,
            log_entry(
                "error",
                "rejected",
                message,
                error_code=SERVICE_MIGRATION_UNSUPPORTED,
                fields=blocked,
            ),
        ]
    await _commit_new(session, deployment)
    if blocked:
        async with open_deploy_resources() as resources:
            await write_audit(
                resources,
                "application.production_deployed",
                application_id,
                actor_id,
                {
                    "deployment_id": deployment_id,
                    "app_version_id": version_id,
                    "version": version_number,
                    "result": FAILED,
                    "environment": PRODUCTION,
                    "triggered_by": triggered_by,
                    "release_request_id": release_request_id,
                    "error_code": SERVICE_MIGRATION_UNSUPPORTED,
                    "services": blocked,
                },
            )
        return await _reload(session, deployment_id)
    await _run(deployment_id)
    return await _reload(session, deployment_id)


async def create_production_rollback(
    session: AsyncSession,
    application_id: uuid.UUID,
    target_version_id: uuid.UUID,
    *,
    triggered_by: str,
    reason: str,
    actor_id: uuid.UUID | None,
) -> Deployment:
    """檢查並建立（commit）一筆 queued 的正式回復部署；回傳（重新讀取的）部署紀錄，不執行。

    錯誤：還沒發布 409 `APP_NOT_DEPLOYED`；目標就是目前的正式版本、或從沒在正式環境成功過
    409 `CONFLICT`；版本不屬於應用 422；已有正式部署進行中 409。
    """
    _check_trigger(triggered_by)
    if not reason.strip():
        raise ValueError("reason 不可空白")
    application = await _lock_application(session, application_id)
    current_id = application.current_version_id
    if current_id is None:
        raise AppError(409, ErrorCode.APP_NOT_DEPLOYED, "這個應用還沒有發布到正式環境")
    if current_id == target_version_id:
        raise AppError(409, ErrorCode.CONFLICT, "這個版本已經是正式環境目前的版本")
    version = await _version_of(session, application_id, target_version_id)
    succeeded_before = await session.scalar(
        select(Deployment.id)
        .where(
            Deployment.application_id == application_id,
            Deployment.app_version_id == target_version_id,
            Deployment.environment == PRODUCTION,
            Deployment.status == "succeeded",
        )
        .limit(1)
    )
    if succeeded_before is None:
        raise AppError(
            409,
            ErrorCode.CONFLICT,
            f"v{version.version} 從來沒有在正式環境部署成功過，不能回復到它",
        )
    await supersede_waiting(session, application_id, PRODUCTION)
    deployment_id = uuid.uuid4()
    deployment = Deployment(
        id=deployment_id,
        application_id=application_id,
        app_version_id=version.id,
        environment=PRODUCTION,
        status="queued",
        triggered_by=triggered_by,
        deployed_by=actor_id,
        rollback_from=current_id,
        rollback_reason=reason.strip()[:1000],
        log=[log_entry("info", "queued", f"正式環境回復到 v{version.version}：{reason.strip()}")],
    )
    await _commit_new(session, deployment)
    return await _reload(session, deployment_id)


async def rollback_production(
    session: AsyncSession,
    application_id: uuid.UUID,
    target_version_id: uuid.UUID,
    *,
    triggered_by: str,
    reason: str,
    actor_id: uuid.UUID | None,
) -> Deployment:
    """把正式環境切回曾經部署成功過的版本（先備份、再 dry-run、再套用與切換），在這個程序內執行完。

    錯誤同 `create_production_rollback`；回復本身的失敗記在部署紀錄。
    """
    deployment = await create_production_rollback(
        session,
        application_id,
        target_version_id,
        triggered_by=triggered_by,
        reason=reason,
        actor_id=actor_id,
    )
    deployment_id = deployment.id
    await _run(deployment_id)
    return await _reload(session, deployment_id)


# ---- 部署當下的自動回復 ----


async def auto_rollback(
    resources: DeployResources,
    deployment: Deployment,
    version: AppVersion,
    failed: DeployOutcome,
) -> DeployOutcome:
    """schema 套用之後失敗：回復上一個正式版本（`current_version_id` 沒有被切換，就是上一版）。"""
    async with resources.session_factory() as session:
        application = await session.scalar(
            select(Application)
            .where(Application.id == deployment.application_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert application is not None  # noqa: S101 - 剛讀過
        code, previous_id = application.code, application.current_version_id
        busy = await session.scalar(
            select(Deployment.id)
            .where(
                Deployment.application_id == application.id,
                Deployment.environment == PRODUCTION,
                Deployment.status.in_(IN_PROGRESS_STATUSES),
            )
            .limit(1)
        )
        if previous_id is None or previous_id == version.id or busy is not None:
            await session.rollback()
            first = previous_id is None or previous_id == version.id
            if first:
                _remove_new_containers(resources, code, deployment)
            why = (
                "第一次發布，沒有上一版可以回復"
                if first
                else "有其他正式部署正在進行，沒有自動回復"
            )
            return DeployOutcome(
                FAILED,
                failed.deployment_id,
                failed.app_version_id,
                failed.version,
                f"{failed.message}（{why}）",
                failed.error_code,
            )
        previous = await session.get(AppVersion, previous_id)
        assert previous is not None  # noqa: S101 - FK SET NULL，非 None 就存在
        rollback = Deployment(
            application_id=application.id,
            app_version_id=previous_id,
            environment=PRODUCTION,
            status="queued",
            triggered_by="auto_rollback",
            deployed_by=deployment.deployed_by,
            rollback_from=version.id,
            rollback_reason=rollback_reason(failed),
            release_request_id=deployment.release_request_id,
            log=[
                log_entry(
                    "warning",
                    "queued",
                    f"v{version.version} 部署到正式環境後失敗（{failed.error_code}），"
                    f"自動回復 v{previous.version}",
                    failed_deployment_id=str(deployment.id),
                )
            ],
        )
        session.add(rollback)
        await session.commit()
        rollback_id, previous_number = rollback.id, previous.version
    result = await execute_deployment(
        resources, rollback_id, auto_rollback=False, emit_completed=False
    )
    await emit_event(
        resources,
        application,
        None,
        "deploy.rolled_back",
        {
            "application_id": application.id,
            "environment": PRODUCTION,
            "failed_deployment_id": deployment.id,
            "deployment_id": rollback_id,
            "from_version": version.version,
            "to_version": previous_number,
            "to_app_version_id": previous_id,
            "result": result.status,
            "reason": failed.message,
            "error_code": failed.error_code,
        },
    )
    return DeployOutcome(
        ROLLED_BACK,
        failed.deployment_id,
        failed.app_version_id,
        failed.version,
        failed.message,
        failed.error_code,
        rollback_deployment_id=rollback_id,
        rollback_version=previous_number,
        rollback_status=result.status,
    )


def _remove_new_containers(
    resources: DeployResources, app_code: str, deployment: Deployment
) -> None:
    """第一次發布失敗：移除這次啟動的正式容器（沒有上一版要留）。服務步驟沒執行就不用清。"""
    if not isinstance((deployment.plan or {}).get("services"), dict):
        return
    job = {
        "deployment_id": str(deployment.id),
        "app_code": app_code,
        "keep": [],
        "environment": PRODUCTION,
    }
    try:
        resources.dispatch_service_cleanup(job)
    except Exception:
        logger.warning(
            "production_cleanup_dispatch_failed", deployment_id=str(deployment.id), exc_info=True
        )


# ---- 步驟 ----


async def _app_code(resources: DeployResources, application_id: uuid.UUID) -> str:
    async with resources.session_factory() as session:
        code = await session.scalar(
            select(Application.code).where(Application.id == application_id)
        )
    assert code is not None  # noqa: S101 - FK 保證
    return str(code)


class AppBackupStep(DispatchAndPollStep):
    """前置步驟：把應用正式 schema 的備份派到 ops 佇列並等結果（`backups.app_schema`）。"""

    name = "backup"
    plan_key = "backup"

    def __init__(self, resources: DeployResources) -> None:
        self._res = resources
        self.poll_interval_seconds = resources.settings.app_backup_poll_seconds
        self.timeout_seconds = resources.settings.app_backup_timeout_seconds

    async def dispatch(self, ctx: DeployContext) -> str:
        code = await _app_code(self._res, ctx.application_id)
        job = AppBackupJob(
            job_id=uuid.uuid4().hex,
            deployment_id=str(ctx.deployment_id),
            app_code=code,
            schema_name=AppTarget(code, PRODUCTION).schema,
            keep=self._res.settings.app_backup_keep,
            deadline=time.time() + self.timeout_seconds,
        )
        try:
            self._res.dispatch_app_backup(job.model_dump(mode="json"))
        except Exception as exc:
            raise DeployStepError(
                APP_BACKUP_FAILED, f"無法把備份工作派到 ops 佇列（{type(exc).__name__}）"
            ) from None
        return job.job_id

    async def poll(self, ctx: DeployContext, job_id: str) -> StepPoll:
        key = result_key(self._res.settings.app_backup_redis_key_prefix, job_id)
        raw = await self._res.redis.get(key)
        if raw is None:
            return StepPoll("running")
        result = json.loads(raw)
        if result.get("status") in ("succeeded", "skipped"):
            return StepPoll("succeeded", detail=result)
        return StepPoll(
            "failed",
            detail=result,
            error_code=APP_BACKUP_FAILED,
            message=str(result.get("message") or "備份失敗"),
        )

    async def __call__(self, ctx: DeployContext) -> None:
        try:
            await super().__call__(ctx)
        except DeployStepError as exc:
            raise DeployStepError(
                APP_BACKUP_FAILED, f"正式部署前的備份失敗，沒有套用任何變更：{exc.message}"
            ) from None
        detail = ctx.plan.get(self.plan_key) or {}
        if detail.get("status") == "succeeded":
            ctx.backup_path = str(detail["path"])
        else:
            ctx.log.append(
                log_entry("info", "backup_skipped", str(detail.get("message") or "不需要備份"))
            )


class RuntimeDryRunStep:
    """回復的前置步驟：先以 dry-run 確認 runtime 不會擋下（型別或關聯實體不同時會擋）。"""

    name = "dry_run"

    def __init__(self, resources: DeployResources) -> None:
        self._res = resources

    async def __call__(self, ctx: DeployContext) -> None:
        try:
            result = await call_runtime_deploy(
                self._res,
                DeployRequest(
                    application_id=ctx.application_id,
                    app_version_id=ctx.app_version_id,
                    deployment_id=ctx.deployment_id,
                    environment=ctx.environment,
                    dry_run=True,
                ),
            )
        except RuntimeCallError as exc:
            raise DeployStepError(exc.error_code, exc.message, exc.fields) from None
        destructive = [d.model_dump(mode="json") for d in result.destructive]
        ctx.plan["dry_run"] = {
            "status": result.status,
            "is_rollback": result.is_rollback,
            "destructive": destructive,
            "retained": [r.model_dump(mode="json") for r in result.retained],
        }
        if result.status == "rejected":
            raise DeployStepError(
                REJECTED,
                "回復目標與正式環境目前的資料結構不相容（欄位型別或關聯實體不同），沒有回復",
                destructive,
            )
        ctx.log.append(log_entry("info", "dry_run_passed", "dry-run 確認這次回復不會被擋下"))


RUNTIME_UNAVAILABLE = "RUNTIME_UNAVAILABLE"


async def fetch_app_health(
    resources: DeployResources,
    code: str,
    *,
    timeout_seconds: float,
    environment: str = PRODUCTION,
) -> AppHealth:
    """runtime 的應用健康（`GET /runtime/internal/apps/{code}/health`）；部署的健康檢查與
    觀察期（P7-h #60）共用。連不上 runtime 丟 `RuntimeCallError(RUNTIME_UNAVAILABLE)`，
    HTTP 錯誤、格式錯誤也丟 `RuntimeCallError`。"""
    path = APP_HEALTH_PATH_TEMPLATE.format(code=code)
    try:
        async with resources.client_factory() as client:
            response = await client.get(
                path,
                params={"environment": environment},
                headers=runtime_headers(resources),
                timeout=timeout_seconds,
            )
    except httpx.HTTPError as exc:
        raise RuntimeCallError(
            RUNTIME_UNAVAILABLE, f"連不上 runtime（{type(exc).__name__}）"
        ) from None
    if response.status_code != 200:
        raise RuntimeCallError(
            f"HTTP_{response.status_code}", f"runtime 回 HTTP {response.status_code}"
        )
    try:
        return AppHealth.model_validate(response.json()["data"])
    except (ValueError, KeyError, TypeError, ValidationError):
        raise RuntimeCallError("RUNTIME_INVALID_RESPONSE", "runtime 回應的格式不正確") from None


class ProductionHealthStep:
    """runtime 的應用健康（schema 就緒、是目標版本、請求角色能查詢），重試 `PROD_HEALTH_CHECK_*`。

    各服務的 health_path 已由 `ServicesDeployStep`（sandbox）以同樣的次數與逾時檢查過；這裡把
    兩者的結果一起寫進 `plan["health"]`。
    """

    name = "health"
    retry_interval_seconds = 2.0

    def __init__(self, resources: DeployResources) -> None:
        self._res = resources
        self.retries = resources.settings.prod_health_check_retries
        self.timeout_seconds = resources.settings.prod_health_check_timeout_seconds

    async def _fetch(self, code: str) -> AppHealth:
        return await fetch_app_health(self._res, code, timeout_seconds=self.timeout_seconds)

    async def __call__(self, ctx: DeployContext) -> None:
        code = await _app_code(self._res, ctx.application_id)
        problem = "沒有檢查"
        health: AppHealth | None = None
        attempts = 0
        for attempts in range(1, self.retries + 1):
            try:
                health = await self._fetch(code)
            except RuntimeCallError as exc:
                problem = exc.message
            else:
                if health.status == "ok" and health.schema_version_id == ctx.app_version_id:
                    problem = ""
                    break
                problem = health.error or (
                    f"狀態 {health.status}，schema 版本 {health.schema_version}"
                )
            if attempts < self.retries:
                await asyncio.sleep(self.retry_interval_seconds)
        services = ctx.plan.get("services")
        ctx.plan["health"] = {
            "attempts": attempts,
            "runtime": health.model_dump(mode="json") if health is not None else None,
            "services": {
                name: entry.get("status")
                for name, entry in (services.items() if isinstance(services, dict) else [])
                if isinstance(entry, dict)
            },
        }
        if problem:
            raise DeployStepError(
                APP_HEALTH_CHECK_FAILED,
                f"正式環境的應用健康檢查 {attempts} 次都沒有通過：{problem}",
            )
        ctx.log.append(log_entry("info", "health_succeeded", "正式環境的健康檢查通過"))


def production_steps(
    resources: DeployResources, *, rollback: bool
) -> tuple[Sequence[DeployStep], Sequence[DeployStep]]:
    """正式部署的（前置步驟, runtime 之後的步驟）。回復多一個 dry-run。"""
    pre: list[DeployStep] = [AppBackupStep(resources)]
    if rollback:
        pre.append(RuntimeDryRunStep(resources))
    return pre, [ServicesDeployStep(resources), ProductionHealthStep(resources)]
