"""部署的完整流程（P4-f #54）：在 #82 的 `DeploymentRunner` 外面加上程式碼服務。

`execute_deployment(resources, deployment_id)`：

1. **等待憑證**：目標版本的服務需要、但 `app_secrets` 還沒設定的憑證 →
   部署 `queued → waiting_secrets`，不呼叫 runtime、不啟動任何 container；
   日誌與稽核只記名稱。IT Admin 補齊後由 api 重新排入。
2. `DeploymentRunner(resources, steps=[ServicesDeployStep])` 執行（介面不變）：runtime 套用 schema →
   啟動服務 container 並健康檢查 → 成功才切換 `test_version_id`。
3. 成功 → SSE `deploy.completed`。
4. 服務起不來或健康檢查失敗
   （`SERVICE_START_FAILED`、`SERVICE_HEALTH_CHECK_FAILED`、`STEP_TIMEOUT`）→
   **自動退回上一版**：`test_version_id` 沒有被切換（還是上一版），建立一筆
   `rollback_from`＝失敗版本的部署並立刻執行（上一版的 container 還在跑就沿用，不在就重新啟動）；
   推 SSE `deploy.rolled_back`、寫稽核 `application.rolled_back`。
   沒有上一版（第一次部署）就只標失敗。

部署任務（`jb_one.run_app_deployment`）、`deploys.run_deployment` 與 AI 任務的「測試環境部署」
階段都走這裡。

**正式環境**（P5-e1 #139）：部署紀錄是 `environment=production` 時，步驟換成
`jb_one_worker.production.production_steps`（前置：備份、回復前的 dry-run；之後：服務、健康檢查），
等待憑證看正式環境的 `app_secrets`；schema 套用之後任何一步失敗都自動回復上一個正式版本
（`production.auto_rollback`），沒有上一版（第一次發布）就只標失敗。SSE 的 `deploy.*` payload
帶 `environment`。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import structlog
from sqlalchemy import select

from app.core.logging import get_logger
from app.models import Application, AppVersion, AuditLog, Deployment, TaskEvent
from app.services.app_secrets import missing_secrets
from app.services.audit import sanitize_details
from app.services.task_events import EventType, publish_events, record_event
from jb_one_worker.deploy_runtime import DeployResources, open_deploy_resources
from jb_one_worker.deploys import FAILED, SKIPPED, SUCCEEDED, DeploymentRunner
from jb_one_worker.service_deploy_step import STEP_NAME, ServicesDeployStep

logger = get_logger(__name__)

WAITING_SECRETS = "waiting_secrets"
ROLLED_BACK = "rolled_back"
ROLLBACK_ERROR_CODES = frozenset(
    {"SERVICE_START_FAILED", "SERVICE_HEALTH_CHECK_FAILED", "STEP_TIMEOUT"}
)


@dataclass(frozen=True)
class DeployOutcome:
    """一次部署（含自動退回）的結果，給 AI 任務的部署階段組人話訊息。"""

    status: str  # succeeded／failed／skipped／waiting_secrets／rolled_back
    deployment_id: uuid.UUID
    app_version_id: uuid.UUID | None = None
    version: int | None = None
    message: str | None = None
    error_code: str | None = None
    missing_secrets: list[str] = field(default_factory=list)
    rollback_deployment_id: uuid.UUID | None = None
    rollback_version: int | None = None
    rollback_status: str | None = None


def _entry(level: str, event: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "at": datetime.now(UTC).isoformat(),
        "level": level,
        "event": event,
        "message": message,
        **extra,
    }


async def run_deployment_flow(deployment_id: uuid.UUID) -> str:
    """部署任務的入口（`jb_one.run_app_deployment`）。"""
    async with open_deploy_resources() as resources:
        outcome = await execute_deployment(resources, deployment_id)
        return outcome.status


async def execute_deployment(
    resources: DeployResources,
    deployment_id: uuid.UUID,
    *,
    task_id: uuid.UUID | None = None,
    auto_rollback: bool = True,
    emit_completed: bool = True,
) -> DeployOutcome:
    """執行一筆部署（含自動退回／回復）；正式部署前後另外呼叫 `production_release` 的掛勾
    （回復的 SSE、通知與平台事件，發布申請的收尾；P5-e2 #77）。"""
    from jb_one_worker.production_release import (
        after_production_deployment,
        before_production_deployment,
    )

    await before_production_deployment(resources, deployment_id)
    outcome = await _execute_deployment(
        resources,
        deployment_id,
        task_id=task_id,
        auto_rollback=auto_rollback,
        emit_completed=emit_completed,
    )
    await after_production_deployment(resources, deployment_id, outcome.status)
    return outcome


async def _execute_deployment(
    resources: DeployResources,
    deployment_id: uuid.UUID,
    *,
    task_id: uuid.UUID | None,
    auto_rollback: bool,
    emit_completed: bool,
) -> DeployOutcome:
    waiting = await _hold_for_secrets(resources, deployment_id)
    if waiting is not None:
        return waiting
    environment, is_rollback = await _environment_of(resources, deployment_id)
    if environment == "production":
        from jb_one_worker.production import production_steps

        pre_steps, steps = production_steps(resources, rollback=is_rollback)
        runner = DeploymentRunner(resources, steps=steps, pre_steps=pre_steps)
    else:
        runner = DeploymentRunner(resources, steps=[ServicesDeployStep(resources)])
    status = await runner.run(deployment_id)
    deployment, version, application = await _load(resources, deployment_id)
    if deployment is None or version is None or application is None:
        return DeployOutcome(status, deployment_id)
    if status == SUCCEEDED:
        _dispatch_cleanup(resources, application, deployment)
        if emit_completed:
            await emit_event(
                resources,
                application,
                task_id,
                "deploy.completed",
                {
                    "deployment_id": deployment.id,
                    "application_id": application.id,
                    "environment": deployment.environment,
                    "app_version_id": version.id,
                    "version": version.version,
                    "rollback_from": deployment.rollback_from,
                    "services": sorted((deployment.plan or {}).get("services") or {}),
                },
            )
        return DeployOutcome(status, deployment.id, version.id, version.version)
    if status == SKIPPED:
        return DeployOutcome(status, deployment.id, version.id, version.version)
    last = (deployment.log or [{}])[-1]
    error_code = str(last.get("error_code") or "")
    message = str(last.get("message") or "部署失敗")
    failed = DeployOutcome(
        FAILED, deployment.id, version.id, version.version, message, error_code or None
    )
    if environment == "production":
        # schema 已套用（runtime 之後的步驟失敗）才需要回復；備份或 dry-run 失敗時什麼都沒動
        if auto_rollback and str(last.get("event") or "").startswith("step_failed:"):
            from jb_one_worker.production import auto_rollback as production_auto_rollback

            return await production_auto_rollback(resources, deployment, version, failed)
        return failed
    if (
        auto_rollback
        and last.get("event") == f"step_failed:{STEP_NAME}"
        and error_code in ROLLBACK_ERROR_CODES
    ):
        return await _auto_rollback(resources, deployment, version, application, failed, task_id)
    return failed


async def _environment_of(resources: DeployResources, deployment_id: uuid.UUID) -> tuple[str, bool]:
    """部署的環境，與它是不是回復（`rollback_from` 非 NULL）。"""
    async with resources.session_factory() as session:
        row = (
            await session.execute(
                select(Deployment.environment, Deployment.rollback_from).where(
                    Deployment.id == deployment_id
                )
            )
        ).first()
    if row is None:
        return "test", False
    return str(row.environment), row.rollback_from is not None


def _dispatch_cleanup(
    resources: DeployResources, application: Application, deployment: Deployment
) -> None:
    """測試環境已切到這一版：派清理工作移除同應用不在這一版名單上的服務 container。

    部署步驟沒有執行（目標與目前版本都沒有服務）時 `plan` 沒有 `services`，不需要清理。
    派送失敗只記日誌：多出來的舊 container 會在下一次成功部署的清理時移除。
    """
    services = (deployment.plan or {}).get("services")
    if not isinstance(services, dict):
        return
    keep = sorted(
        host
        for entry in services.values()
        if isinstance(entry, dict) and (host := urlsplit(str(entry.get("base_url") or "")).hostname)
    )
    job = {
        "deployment_id": str(deployment.id),
        "app_code": application.code,
        "keep": keep,
        "environment": deployment.environment,
    }
    try:
        resources.dispatch_service_cleanup(job)
    except Exception:
        logger.warning(
            "service_cleanup_dispatch_failed", deployment_id=str(deployment.id), exc_info=True
        )


async def _load(
    resources: DeployResources, deployment_id: uuid.UUID
) -> tuple[Deployment | None, AppVersion | None, Application | None]:
    async with resources.session_factory() as session:
        deployment = await session.get(Deployment, deployment_id, populate_existing=True)
        if deployment is None:
            return None, None, None
        version = await session.get(AppVersion, deployment.app_version_id)
        application = await session.get(
            Application, deployment.application_id, populate_existing=True
        )
        return deployment, version, application


# ---- 1. 等待憑證 ----


async def _hold_for_secrets(
    resources: DeployResources, deployment_id: uuid.UUID
) -> DeployOutcome | None:
    async with resources.session_factory() as session:
        deployment = await session.scalar(
            select(Deployment)
            .where(Deployment.id == deployment_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if deployment is None or deployment.status != "queued":
            await session.rollback()
            return None
        version = await session.get(AppVersion, deployment.app_version_id)
        services = version.services if version is not None else {}
        environment = deployment.environment
        missing = await missing_secrets(session, deployment.application_id, services, environment)
        if not missing:
            await session.rollback()
            return None
        where = "正式環境" if environment == "production" else "測試環境"
        message = (
            f"等待{where}的應用憑證："
            + "、".join(missing)
            + f"；IT Admin 在應用的「憑證設定」填入{where}的值後會自動重新部署"
        )
        deployment.status = WAITING_SECRETS
        deployment.log = [
            *deployment.log,
            _entry("warning", WAITING_SECRETS, message, missing_secrets=missing),
        ]
        application_id, deployed_by = deployment.application_id, deployment.deployed_by
        version_id = deployment.app_version_id
        version_number = version.version if version is not None else None
        await session.commit()
    await write_audit(
        resources,
        "application.deployed",
        application_id,
        deployed_by,
        {
            "deployment_id": deployment_id,
            "app_version_id": version_id,
            "version": version_number,
            "result": WAITING_SECRETS,
            "missing_secrets": missing,
            "environment": environment,
        },
    )
    return DeployOutcome(
        WAITING_SECRETS,
        deployment_id,
        version_id,
        version_number,
        message,
        "SECRETS_MISSING",
        missing,
    )


# ---- 4. 自動退回 ----


async def _auto_rollback(
    resources: DeployResources,
    deployment: Deployment,
    version: AppVersion,
    application: Application,
    failed: DeployOutcome,
    task_id: uuid.UUID | None,
) -> DeployOutcome:
    async with resources.session_factory() as session:
        locked = await session.scalar(
            select(Application)
            .where(Application.id == application.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert locked is not None  # noqa: S101 - 剛讀過
        previous_id = locked.test_version_id
        busy = await session.scalar(
            select(Deployment.id)
            .where(
                Deployment.application_id == application.id,
                Deployment.environment == "test",
                Deployment.status.in_(("queued", "running")),
            )
            .limit(1)
        )
        if previous_id is None or previous_id == version.id or busy is not None:
            await session.rollback()
            reason = (
                "沒有上一版可以退回"
                if previous_id is None or previous_id == version.id
                else "有其他部署正在進行，沒有自動退回"
            )
            return DeployOutcome(
                FAILED,
                failed.deployment_id,
                failed.app_version_id,
                failed.version,
                f"{failed.message}（{reason}）",
                failed.error_code,
            )
        previous = await session.get(AppVersion, previous_id)
        assert previous is not None  # noqa: S101 - FK SET NULL，非 None 就存在
        rollback = Deployment(
            application_id=application.id,
            app_version_id=previous_id,
            environment="test",
            status="queued",
            triggered_by="auto_rollback",
            deployed_by=deployment.deployed_by,
            rollback_from=version.id,
            rollback_reason=rollback_reason(failed),
            log=[
                _entry(
                    "warning",
                    "queued",
                    f"v{version.version} 的程式碼服務沒有通過健康檢查，"
                    f"自動退回 v{previous.version}",
                    failed_deployment_id=str(deployment.id),
                )
            ],
        )
        session.add(rollback)
        await session.commit()
        rollback_id, previous_number = rollback.id, previous.version
    result = await execute_deployment(
        resources, rollback_id, task_id=task_id, auto_rollback=False, emit_completed=False
    )
    await emit_event(
        resources,
        application,
        task_id,
        "deploy.rolled_back",
        {
            "application_id": application.id,
            "environment": "test",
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
    await write_audit(
        resources,
        "application.rolled_back",
        application.id,
        deployment.deployed_by,
        {
            "automatic": True,
            "failed_deployment_id": deployment.id,
            "deployment_id": rollback_id,
            "from_app_version_id": version.id,
            "to_app_version_id": previous_id,
            "result": result.status,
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


def rollback_reason(failed: DeployOutcome) -> str:
    """`deployments.rollback_reason`：失敗碼與摘要（最多 1000 字）。"""
    return f"{failed.error_code or 'DEPLOY_FAILED'}：{failed.message or '部署失敗'}"[:1000]


# ---- SSE 與稽核 ----


async def emit_event(
    resources: DeployResources,
    application: Application,
    task_id: uuid.UUID | None,
    event_type: EventType,
    payload: dict[str, Any],
) -> None:
    try:
        async with resources.session_factory() as session:
            event: TaskEvent = await record_event(
                session,
                task_id=task_id,
                project_id=application.project_id,
                event_type=event_type,
                payload=payload,
            )
            await session.commit()
        await publish_events(resources.redis, [event])
    except Exception:
        # 事件失敗不影響部署結果（部署紀錄本身已寫入）
        logger.warning("deploy_event_failed", event_type=event_type, exc_info=True)


async def write_audit(
    resources: DeployResources,
    action: str,
    application_id: uuid.UUID,
    user_id: uuid.UUID | None,
    details: dict[str, Any],
) -> None:
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    entry = AuditLog(
        user_id=user_id,
        action=action,
        resource_type="application",
        resource_id=str(application_id),
        request_id=str(request_id) if request_id else None,
        details=sanitize_details(details),
    )
    try:
        async with resources.session_factory() as session:
            session.add(entry)
            await session.commit()
    except Exception:
        logger.exception("deploy_audit_failed", action=action, application_id=str(application_id))
