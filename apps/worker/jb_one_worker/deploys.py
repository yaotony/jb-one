"""執行一次應用部署（#82）。

流程：

1. 鎖住 `deployments` 那一列；不是 `queued` 就略過（Celery 重送時不重複執行），
   否則轉成 `running`、記 `started_at` 與日誌。
2. 呼叫 runtime 的內部介面 `POST /runtime/internal/deployments`（帶 `deployment_id`）。
3. runtime 回 `applied`／`noop`：同一個交易把 deployment 標成 `succeeded` 並存計畫，應用的
   `test_version_id` 指向目標版本、狀態改 `testing`，目標版本 `deployed`、同應用其他
   `deployed` 的版本改 `superseded`；commit 後 publish 快取失效通知，讓 runtime 立刻讀到新版本。
4. runtime 回 `rejected`（有破壞性變更）：deployment `failed`，計畫與欄位清單寫進日誌；
   版本與應用都不動。
5. HTTP 錯誤或例外：`failed`，日誌記 `error_code` 與簡短訊息（只寫例外類別名稱，不寫 URL 或密鑰）。
6. 不論結果都寫一筆稽核 `application.deployed`。

worker 中途死掉時，`running` 的部署不會自動轉成失敗（owner 決定：不處理）。

**可插入的步驟（給 #54）**：runtime 套用 schema 成功之後、切換測試版本之前，依序執行
`DeploymentRunner(steps=[...])` 的每個 `DeployStep`。步驟可以在 `ctx.plan` 加自己的段落
（例如 `ctx.plan["services"]`，`deployments.plan` 是 dict，前端不認得的段落會略過）、
在 `ctx.log` 加日誌；要讓部署失敗就丟 `DeployStepError`（這時 schema 已套用，但
`test_version_id` 不切換，加法 DDL 留著不影響舊版本）。預設沒有任何步驟。

注意：部署任務跑在一般 worker（`agents` 佇列），**它沒有掛 Docker socket**。需要操作容器的步驟
（例如啟動程式碼服務）不能在這裡直接做，要把工作派到 `sandbox` 佇列
（只有 sandbox-worker 掛 socket），再輪詢結果；範本見 `DispatchAndPollStep`。

**環境**（P5-e1 #139）：部署紀錄的 `environment` 決定 runtime 套用到哪個 schema，以及成功時切換
哪個指標——測試環境切 `test_version_id`（狀態改 `testing`，已發布的應用維持 `published`）；正式環境
切 `current_version_id`、狀態改 `published`、第一次時寫 `published_at`，版本的 `status`
（deployed／superseded 是測試環境的狀態）不動。**前置步驟**（`pre_steps`）在呼叫 runtime 之前執行
（正式環境的備份與回復前的 dry-run）；前置步驟失敗時 runtime 完全沒被呼叫。稽核：測試環境
`application.deployed`；正式環境 `application.production_deployed`，回復（`rollback_from` 非 NULL）
`application.production_rolled_back`。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import httpx
import structlog
from pydantic import ValidationError
from sqlalchemy import select, update

from app.core.logging import get_logger
from app.models import Application, AppVersion, AuditLog, Deployment
from app.services.audit import sanitize_details
from jb_one_runtime.contracts import (
    DEPLOYMENTS_PATH,
    INVALIDATION_CHANNEL,
    DeployRequest,
    DeployResult,
    Environment,
)
from jb_one_worker.deploy_runtime import DeployResources

logger = get_logger(__name__)

SUCCEEDED = "succeeded"
FAILED = "failed"
SKIPPED = "skipped"

RUNTIME_UNAVAILABLE = "RUNTIME_UNAVAILABLE"
RUNTIME_INVALID_RESPONSE = "RUNTIME_INVALID_RESPONSE"
INTERNAL_ERROR = "INTERNAL_ERROR"
REJECTED = "DEPLOYMENT_REJECTED"


async def run_deployment(deployment_id: uuid.UUID) -> str:
    """執行一次部署（部署任務與其他呼叫端的入口）。

    P4-f（#54）起走 `deploy_flow`：等待憑證、`DeploymentRunner(steps=[ServicesDeployStep])`
    （程式碼服務 container 與健康檢查）、自動退回。目標版本與目前測試版本都沒有程式碼服務時，
    行為與 #82 相同。回傳值多了 `waiting_secrets`、`rolled_back`。
    """
    from jb_one_worker.deploy_flow import run_deployment_flow

    return await run_deployment_flow(deployment_id)


def _entry(level: str, event: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "at": datetime.now(UTC).isoformat(),
        "level": level,
        "event": event,
        "message": message,
        **extra,
    }


def _plan_of(result: DeployResult) -> dict[str, Any]:
    return {
        "status": result.status,
        "operations": [op.model_dump(mode="json") for op in result.operations],
        "destructive": [d.model_dump(mode="json") for d in result.destructive],
        "retained": [r.model_dump(mode="json") for r in result.retained],
        "is_rollback": result.is_rollback,
        "from_app_version_id": (
            str(result.from_app_version_id) if result.from_app_version_id else None
        ),
    }


@dataclass
class DeployContext:
    """傳給每個 `DeployStep` 的部署狀態。

    `plan`、`log` 會寫進 `deployments.plan`／`deployments.log`；`backup_path`
    （正式環境備份步驟寫入）寫進 `deployments.backup_path`。前置步驟執行時 runtime 還沒被呼叫，
    `result` 是 None。
    """

    deployment_id: uuid.UUID
    application_id: uuid.UUID
    app_version_id: uuid.UUID
    result: DeployResult | None
    plan: dict[str, Any]
    log: list[dict[str, Any]] = field(default_factory=list)
    environment: Environment = "test"
    rollback_from: uuid.UUID | None = None
    backup_path: str | None = None


class DeployStep(Protocol):
    """runtime 套用 schema 之後、切換測試版本之前執行的一步。

    例如 #54 的「啟動程式碼服務 container」。步驟在一般 worker 執行，沒有 Docker socket；
    要操作容器就把工作派到 `sandbox` 佇列並輪詢結果（見 `DispatchAndPollStep`）。
    """

    name: str

    async def __call__(self, ctx: DeployContext) -> None: ...


class DeployStepError(Exception):
    """步驟失敗：部署標成 failed，`error_code`、`message`、`fields` 寫進日誌。"""

    def __init__(self, error_code: str, message: str, fields: list[Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.fields = fields


@dataclass(frozen=True)
class StepPoll:
    """`DispatchAndPollStep.poll` 的結果。

    狀態是還在跑（running）、成功或失敗，可附帶要寫進 plan 的內容（`detail`）。
    """

    status: Literal["running", "succeeded", "failed"]
    detail: Any = None
    error_code: str | None = None
    message: str | None = None


class DispatchAndPollStep(ABC):
    """「派工＋輪詢」步驟的範本（給 #54；本票沒有任何實作）。

    子類別實作 `dispatch`（例如建立一筆工作紀錄後 `apply_async(queue="sandbox")`，回傳工作 id）與
    `poll`（讀工作紀錄的狀態）。結果寫進 `ctx.plan[plan_key]`；逾時或失敗丟 `DeployStepError`。
    """

    name: str = "dispatch_and_poll"
    plan_key: str = "step"
    poll_interval_seconds: float = 3.0
    timeout_seconds: float = 600.0

    @abstractmethod
    async def dispatch(self, ctx: DeployContext) -> str:
        """把工作派到別的佇列，回傳之後輪詢用的工作 id。"""

    @abstractmethod
    async def poll(self, ctx: DeployContext, job_id: str) -> StepPoll:
        """查詢工作狀態。"""

    async def __call__(self, ctx: DeployContext) -> None:
        job_id = await self.dispatch(ctx)
        ctx.log.append(_entry("info", f"{self.name}_dispatched", "已派出工作", job_id=job_id))
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            result = await self.poll(ctx, job_id)
            if result.status != "running":
                break
            if time.monotonic() >= deadline:
                raise DeployStepError(
                    "STEP_TIMEOUT", f"步驟 {self.name} 超過 {self.timeout_seconds:g} 秒沒有完成"
                )
            await asyncio.sleep(self.poll_interval_seconds)
        ctx.plan[self.plan_key] = result.detail
        if result.status == "failed":
            raise DeployStepError(
                result.error_code or "STEP_FAILED", result.message or f"步驟 {self.name} 失敗"
            )
        ctx.log.append(_entry("info", f"{self.name}_succeeded", f"步驟 {self.name} 完成"))


class RuntimeCallError(Exception):
    """呼叫 runtime 失敗（連線、HTTP 錯誤、回應格式不對）；訊息已整理成可寫進日誌的簡短說明。"""

    def __init__(self, error_code: str, message: str, fields: list[Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.fields = fields


def runtime_headers(resources: DeployResources) -> dict[str, str]:
    """內部介面的 header：Bearer 內部密鑰與目前的 request id。"""
    secret = resources.settings.runtime_internal_secret.get_secret_value()
    headers = {"Authorization": f"Bearer {secret}"}
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    if request_id:
        headers["X-Request-ID"] = str(request_id)
    return headers


async def call_runtime_deploy(resources: DeployResources, request: DeployRequest) -> DeployResult:
    """`POST /runtime/internal/deployments`；失敗丟 `RuntimeCallError`。"""
    try:
        async with resources.client_factory() as client:
            response = await client.post(
                DEPLOYMENTS_PATH,
                json=request.model_dump(mode="json"),
                headers=runtime_headers(resources),
            )
    except httpx.HTTPError as exc:
        raise RuntimeCallError(
            RUNTIME_UNAVAILABLE, f"無法連線到 runtime（{type(exc).__name__}）"
        ) from None
    if response.status_code != 200:
        raise _http_failure(response)
    try:
        return DeployResult.model_validate(response.json()["data"])
    except (ValueError, KeyError, TypeError, ValidationError):
        raise RuntimeCallError(RUNTIME_INVALID_RESPONSE, "runtime 回應的格式不正確") from None


@dataclass(frozen=True)
class _Started:
    application_id: uuid.UUID
    app_version_id: uuid.UUID
    environment: Environment
    rollback_from: uuid.UUID | None


class DeploymentRunner:
    def __init__(
        self,
        resources: DeployResources,
        steps: Sequence[DeployStep] = (),
        *,
        pre_steps: Sequence[DeployStep] = (),
    ) -> None:
        self._res = resources
        self._steps = tuple(steps)
        self._pre_steps = tuple(pre_steps)

    async def run(self, deployment_id: uuid.UUID) -> str:
        started = await self._start(deployment_id)
        if started is None:
            return SKIPPED
        ctx = DeployContext(
            deployment_id,
            started.application_id,
            started.app_version_id,
            None,
            {},
            environment=started.environment,
            rollback_from=started.rollback_from,
        )
        try:
            for step in self._pre_steps:
                try:
                    await step(ctx)
                except DeployStepError as exc:
                    await self._finish_failed(
                        ctx,
                        error_code=exc.error_code,
                        event=f"pre_step_failed:{step.name}",
                        message=exc.message,
                        fields=exc.fields,
                    )
                    return FAILED
            result = await call_runtime_deploy(
                self._res,
                DeployRequest(
                    application_id=ctx.application_id,
                    app_version_id=ctx.app_version_id,
                    deployment_id=deployment_id,
                    environment=ctx.environment,
                ),
            )
            ctx.result = result
            ctx.plan = {**_plan_of(result), **ctx.plan}
            if result.status in ("applied", "noop"):
                for step in self._steps:
                    try:
                        await step(ctx)
                    except DeployStepError as exc:
                        await self._finish_failed(
                            ctx,
                            error_code=exc.error_code,
                            event=f"step_failed:{step.name}",
                            message=exc.message,
                            fields=exc.fields,
                        )
                        return FAILED
                await self._succeed(ctx)
                return SUCCEEDED
            if result.status == "rejected":
                await self._finish_failed(
                    ctx,
                    error_code=REJECTED,
                    event="rejected",
                    message="有破壞性變更，部署未套用",
                    fields=[d.model_dump(mode="json") for d in result.destructive],
                )
                return FAILED
            raise RuntimeCallError(
                RUNTIME_INVALID_RESPONSE, f"runtime 回報了非預期的狀態 {result.status}"
            )
        except RuntimeCallError as exc:
            await self._finish_failed(
                ctx,
                error_code=exc.error_code,
                event="failed",
                message=exc.message,
                fields=exc.fields,
            )
        except Exception as exc:
            logger.exception("deployment_unexpected_error", deployment_id=str(deployment_id))
            await self._finish_failed(
                ctx,
                error_code=INTERNAL_ERROR,
                event="failed",
                message=f"部署時發生未預期的錯誤（{type(exc).__name__}）",
            )
        return FAILED

    # ---- 1. 開始 ----

    async def _start(self, deployment_id: uuid.UUID) -> _Started | None:
        async with self._res.session_factory() as session:
            deployment = await session.scalar(
                select(Deployment)
                .where(Deployment.id == deployment_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if deployment is None or deployment.status != "queued":
                await session.rollback()
                return None
            deployment.status = "running"
            deployment.started_at = datetime.now(UTC)
            deployment.log = [*deployment.log, _entry("info", "started", "開始部署")]
            started = _Started(
                deployment.application_id,
                deployment.app_version_id,
                "production" if deployment.environment == "production" else "test",
                deployment.rollback_from,
            )
            await session.commit()
            return started

    # ---- 3. 成功 ----

    async def _succeed(self, ctx: DeployContext) -> None:
        deployment_id, application_id = ctx.deployment_id, ctx.application_id
        app_version_id, result = ctx.app_version_id, ctx.result
        assert result is not None  # noqa: S101 - runtime 回 applied／noop 才會走到這裡
        production = ctx.environment == "production"
        async with self._res.session_factory() as session:
            deployment = await session.get(Deployment, deployment_id, populate_existing=True)
            application = await session.get(Application, application_id, populate_existing=True)
            version = await session.get(AppVersion, app_version_id, populate_existing=True)
            assert deployment is not None  # noqa: S101 - 剛剛才鎖過
            assert application is not None  # noqa: S101 - FK CASCADE 保證存在
            assert version is not None  # noqa: S101 - FK RESTRICT 保證存在
            now = datetime.now(UTC)
            deployment.status = "succeeded"
            deployment.completed_at = now
            deployment.plan = ctx.plan
            if ctx.backup_path is not None:
                deployment.backup_path = ctx.backup_path
            noop_message = "這個版本已經是正式版本" if production else "這個版本已經是測試版本"
            deployment.log = [
                *deployment.log,
                *ctx.log,
                _entry(
                    "info",
                    "succeeded",
                    "部署完成" if result.status == "applied" else noop_message,
                    status=result.status,
                    operations=len(result.operations),
                ),
            ]
            if production:
                application.current_version_id = app_version_id
                application.status = "published"
                if application.published_at is None:
                    application.published_at = now
            else:
                application.test_version_id = app_version_id
                if application.status != "published":
                    application.status = "testing"
                version.status = "deployed"
                await session.execute(
                    update(AppVersion)
                    .where(
                        AppVersion.application_id == application_id,
                        AppVersion.status == "deployed",
                        AppVersion.id != app_version_id,
                    )
                    .values(status="superseded")
                )
            code = application.code
            version_number = version.version
            audit = _AuditInfo.of(deployment)
            await session.commit()
        await self._publish_invalidation(code, application_id)
        await self._audit(
            application_id,
            audit,
            deployment_id=deployment_id,
            app_version_id=app_version_id,
            version=version_number,
            result=SUCCEEDED,
            operations_count=len(result.operations),
            destructive_count=0,
        )

    async def _publish_invalidation(self, code: str, application_id: uuid.UUID) -> None:
        message = json.dumps({"code": code, "application_id": str(application_id)})
        try:
            await self._res.redis.publish(INVALIDATION_CHANNEL, message)
        except Exception:
            # 通知失敗不影響部署結果；runtime 的快取最多 TTL 之後也會重讀
            logger.warning("runtime_invalidation_publish_failed", code=code, exc_info=True)

    # ---- 4／5. 失敗 ----

    async def _finish_failed(
        self,
        ctx: DeployContext,
        *,
        error_code: str,
        event: str,
        message: str,
        fields: list[Any] | None = None,
    ) -> None:
        result = ctx.result
        extra: dict[str, Any] = {"error_code": error_code}
        if fields is not None:
            extra["fields"] = fields
        async with self._res.session_factory() as session:
            deployment = await session.get(Deployment, ctx.deployment_id, populate_existing=True)
            version_number = await session.scalar(
                select(AppVersion.version).where(AppVersion.id == ctx.app_version_id)
            )
            assert deployment is not None  # noqa: S101 - 剛剛才鎖過
            deployment.status = FAILED
            deployment.completed_at = datetime.now(UTC)
            if ctx.plan:
                deployment.plan = ctx.plan
            if ctx.backup_path is not None:
                deployment.backup_path = ctx.backup_path
            deployment.log = [
                *deployment.log,
                *ctx.log,
                _entry("error", event, message, **extra),
            ]
            audit = _AuditInfo.of(deployment)
            await session.commit()
        await self._audit(
            ctx.application_id,
            audit,
            deployment_id=ctx.deployment_id,
            app_version_id=ctx.app_version_id,
            version=version_number,
            result=FAILED,
            operations_count=len(result.operations) if result else 0,
            destructive_count=len(result.destructive) if result else 0,
            error_code=error_code,
        )

    # ---- 6. 稽核 ----

    async def _audit(
        self,
        application_id: uuid.UUID,
        info: _AuditInfo,
        *,
        deployment_id: uuid.UUID,
        app_version_id: uuid.UUID,
        version: int | None,
        result: str,
        operations_count: int,
        destructive_count: int,
        error_code: str | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "deployment_id": deployment_id,
            "app_version_id": app_version_id,
            "version": version,
            "result": result,
            "rollback_from": info.rollback_from,
            "operations_count": operations_count,
            "destructive_count": destructive_count,
        }
        if error_code is not None:
            details["error_code"] = error_code
        if info.environment == "production":
            details.update(
                environment="production",
                triggered_by=info.triggered_by,
                backup_path=info.backup_path,
                rollback_reason=info.rollback_reason,
                release_request_id=info.release_request_id,
            )
        request_id = structlog.contextvars.get_contextvars().get("request_id")
        entry = AuditLog(
            user_id=info.user_id,
            action=info.action,
            resource_type="application",
            resource_id=str(application_id),
            request_id=str(request_id) if request_id else None,
            details=sanitize_details(details),
        )
        try:
            async with self._res.session_factory() as session:
                session.add(entry)
                await session.commit()
        except Exception:
            # 稽核寫入失敗不可把已完成的部署改成失敗
            logger.exception("deployment_audit_failed", deployment_id=str(deployment_id))


@dataclass(frozen=True)
class _AuditInfo:
    """寫稽核需要的部署欄位（在 commit 之前從 ORM 物件取出）。"""

    user_id: uuid.UUID | None
    environment: str
    triggered_by: str
    rollback_from: uuid.UUID | None
    rollback_reason: str | None
    backup_path: str | None
    release_request_id: uuid.UUID | None

    @classmethod
    def of(cls, deployment: Deployment) -> _AuditInfo:
        return cls(
            deployment.deployed_by,
            deployment.environment,
            deployment.triggered_by,
            deployment.rollback_from,
            deployment.rollback_reason,
            deployment.backup_path,
            deployment.release_request_id,
        )

    @property
    def action(self) -> str:
        if self.environment != "production":
            return "application.deployed"
        if self.rollback_from is not None:
            return "application.production_rolled_back"
        return "application.production_deployed"


def _http_failure(response: httpx.Response) -> RuntimeCallError:
    error_code = f"HTTP_{response.status_code}"
    fields: list[Any] | None = None
    try:
        error = response.json()["error"]
        error_code = str(error["code"])
        if error_code == "DSL_INVALID" and isinstance(error.get("details"), list):
            fields = error["details"]
    except (ValueError, KeyError, TypeError):
        pass
    return RuntimeCallError(
        error_code, f"runtime 回傳錯誤（HTTP {response.status_code}，{error_code}）", fields
    )
