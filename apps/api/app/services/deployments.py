"""部署到測試環境與重設測試資料（#82）。

- 建立部署（`create_deployment`）：只建立 `queued` 的 `deployments` 紀錄，實際套用 DSL 由 worker
  （`jb_one_worker.deploys.run_deployment`）呼叫 runtime 的內部介面完成。
  順序：管理權限 403 → 專案已封存 409 → 版本不存在或不屬於這個應用 422 → 版本已退回 409 →
  鎖住應用後已有 queued／running 的部署 409。
- 切回舊版：目標版本號小於目前測試版本號時，`rollback_from` 記「目前測試版本的 id」。
- 回復（P4-f #54，`POST /applications/{id}/environments/test/rollback`）：`rollback=True`，
  目標可以是任何不是目前測試版本的舊版（版本號比較不限），`rollback_from` 一律記目前測試版本；
  沒有測試版本 409 `APP_NOT_DEPLOYED`、目標就是目前測試版本 409。
- 等待憑證（`waiting_secrets`，P4-f #54）不算進行中；建立新的部署時，同應用還在等憑證的舊部署
  改成 failed（記「已由新的部署取代」），免得補齊憑證後又把舊版本部署上去。
- 重設測試資料（`reset_test_data`）：api 直接呼叫 runtime 的內部介面（Bearer 內部密鑰），
  成功與失敗都寫稽核 `application.test_data_reset`。
- 環境（P5-e1 #139）：這裡只建立**測試環境**的部署（`triggered_by` 依呼叫端：畫面 `user`、
  AI 任務 `agent`）；「進行中」只看同一個環境，正式部署進行中不會擋測試環境的部署。正式部署
  沒有公開端點，由 `jb_one_worker.production` 建立。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from app.api.deps import CurrentUser
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, Application, AppVersion, Deployment, TaskEvent
from app.schemas.application import (
    DeploymentCreate,
    DeploymentData,
    DeploymentDetailData,
    DeploymentListItem,
    TestDataResetData,
    TestDataResetRequest,
)
from app.schemas.common import ErrorCode
from app.services import agent_tasks as tasks
from app.services import task_controls as controls
from app.services.applications import (
    ApplicationAccess,
    application_visibility,
    serialize_deployment_items,
    serialize_deployments,
    visible_application,
)
from app.services.audit import AuditRecorder
from app.services.events import emit_task_outcome
from app.services.project_scope import ARCHIVED
from app.services.task_failures import AGENT_ERROR, failure

logger = get_logger(__name__)

IN_PROGRESS_STATUSES = ("queued", "running")
_DEPLOY_DENIED = "只有專案 owner 或應用管理者可以部署應用"
_RESET_DENIED = "只有專案 owner 或應用管理者可以重設測試資料"
_DEPLOYMENT_NOT_FOUND = "找不到這筆部署"
_IN_PROGRESS = "這個應用有部署正在進行，請等它完成"
QUEUE_UNAVAILABLE_MESSAGE = "部署佇列暫時無法使用，部署沒有開始；請稍後重試"
_RUNTIME_UNAVAILABLE = "應用執行服務暫時無法使用，測試資料沒有重設；請稍後重試"


def log_entry(level: str, event: str, message: str, **extra: Any) -> dict[str, Any]:
    """部署日誌的一筆：時間、層級、事件、訊息。"""
    return {
        "at": datetime.now(UTC).isoformat(),
        "level": level,
        "event": event,
        "message": message,
        **extra,
    }


# ---- 建立部署 ----


async def _ensure_no_deployment_in_progress(
    session: AsyncSession, application_id: uuid.UUID, environment: str = "test"
) -> None:
    running = await session.scalar(
        select(Deployment.id)
        .where(
            Deployment.application_id == application_id,
            Deployment.environment == environment,
            Deployment.status.in_(IN_PROGRESS_STATUSES),
        )
        .limit(1)
    )
    if running is not None:
        raise AppError(409, ErrorCode.DEPLOYMENT_IN_PROGRESS, _IN_PROGRESS)


async def create_deployment(
    session: AsyncSession,
    current: CurrentUser,
    access: ApplicationAccess,
    payload: DeploymentCreate,
    *,
    rollback: bool = False,
    events_out: list[TaskEvent] | None = None,
) -> Deployment:
    """檢查後建立 `queued` 的部署並 commit；呼叫端再把它交給 worker。

    `events_out`：被取代的「等待憑證」部署連帶失敗的 AI 任務事件，呼叫端 commit 後推播。
    """
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, _DEPLOY_DENIED)
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能部署應用")
    application_id = access.application.id
    version = await session.get(AppVersion, payload.app_version_id)
    if version is None or version.application_id != application_id:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "找不到這個版本，或它不屬於這個應用",
            details=[{"field": "app_version_id", "message": "找不到這個版本，或它不屬於這個應用"}],
        )
    if version.status == "rejected":
        raise AppError(409, ErrorCode.CONFLICT, "已退回的版本不能部署")

    deployment, superseded = await prepare_test_deployment(
        session,
        application_id,
        version,
        deployed_by=current.user.id,
        rollback=rollback,
        message="已排入回復（切回指定版本）" if rollback else "已排入部署佇列",
    )
    if events_out is not None:
        events_out.extend(superseded)
    await session.commit()
    await session.refresh(deployment)
    return deployment


async def prepare_test_deployment(
    session: AsyncSession,
    application_id: uuid.UUID,
    version: AppVersion,
    *,
    deployed_by: uuid.UUID | None,
    message: str,
    rollback: bool = False,
    triggered_by: str = "user",
) -> tuple[Deployment, list[TaskEvent]]:
    """建立 `queued` 的測試環境部署（api 的 `create_deployment` 與 worker 共用；不 commit）。

    1. 鎖住應用那一列（同時送出的部署會排隊，第二個看得到第一個）；
    2. 已有 queued／running 的部署 → 409 `DEPLOYMENT_IN_PROGRESS`；
    3. 決定 `rollback_from`：明確的回復（`rollback=True`）或目標版本號小於目前測試版本號時，
       記「目前測試版本的 id」；
    4. 同應用還在「等待憑證」的舊部署改成 failed（`supersede_waiting`；不然補齊憑證後
       會把舊版蓋回）；
    5. 建立部署並 flush。

    回傳（部署, 要在 commit 後推播的 `task.status` 事件）。
    """
    # session 是 expire_on_commit=False，重新讀取最新值
    application = await session.scalar(
        select(Application)
        .where(Application.id == application_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if application is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個應用")
    await _ensure_no_deployment_in_progress(session, application_id)

    rollback_from: uuid.UUID | None = None
    if rollback:
        if application.test_version_id is None:
            raise AppError(409, ErrorCode.APP_NOT_DEPLOYED, "這個應用還沒有部署到測試環境")
        if application.test_version_id == version.id:
            raise AppError(409, ErrorCode.CONFLICT, "這個版本已經是測試環境目前的版本")
        rollback_from = application.test_version_id
    elif application.test_version_id is not None:
        current_version = await session.scalar(
            select(AppVersion.version).where(AppVersion.id == application.test_version_id)
        )
        if current_version is not None and version.version < current_version:
            rollback_from = application.test_version_id

    superseded = await supersede_waiting(session, application_id)
    deployment = Deployment(
        application_id=application_id,
        app_version_id=version.id,
        environment="test",
        status="queued",
        triggered_by=triggered_by,
        deployed_by=deployed_by,
        rollback_from=rollback_from,
        log=[log_entry("info", "queued", message)],
    )
    session.add(deployment)
    await session.flush()
    return deployment, superseded


async def supersede_waiting(
    session: AsyncSession, application_id: uuid.UUID, environment: str = "test"
) -> list[TaskEvent]:
    """同應用、同環境還在等憑證的部署改成 failed（被新的部署取代）。不 commit。

    AI 任務的「測試環境部署」階段若正在等這筆部署，階段與父任務一起改成 failed（不然會永遠等下去）；
    回傳要推播的 `task.status` 事件（呼叫端 commit 後推播）。
    """
    from app.services.app_secrets import waiting_stage

    waiting = await session.scalars(
        select(Deployment)
        .where(
            Deployment.application_id == application_id,
            Deployment.environment == environment,
            Deployment.status == "waiting_secrets",
        )
        .with_for_update()
    )
    events: list[TaskEvent] = []
    for old in list(waiting):
        old.status = "failed"
        old.completed_at = datetime.now(UTC)
        old.log = [
            *old.log,
            log_entry(
                "warning", "superseded", "已由新的部署取代，不再等待憑證", error_code="SUPERSEDED"
            ),
        ]
        child = await waiting_stage(session, old.id)
        if child is None or child.parent_task_id is None:
            continue
        parent = await session.get(AgentTask, child.parent_task_id, with_for_update=True)
        error = failure(
            AGENT_ERROR,
            "等待應用憑證的部署已由新的部署取代，這次部署沒有進行；需要時請重新執行",
            stage=child.stage,
            detail_code="DEPLOY_SUPERSEDED",
        )
        tasks.transition(child, "failed", error=error)
        events.append(await controls.status_event(session, child))
        if parent is not None and parent.status == "waiting_user":
            tasks.transition(parent, "failed", error=error)
            await emit_task_outcome(session, parent)
            events.append(await controls.status_event(session, parent))
    return events


async def mark_queue_unavailable(session: AsyncSession, deployment: Deployment) -> None:
    """交付 worker 失敗：還在 queued 的部署標成 failed 並記原因。"""
    await session.refresh(deployment)
    if deployment.status != "queued":
        return
    deployment.status = "failed"
    deployment.completed_at = datetime.now(UTC)
    deployment.log = [
        *deployment.log,
        log_entry(
            "error", "queue_unavailable", QUEUE_UNAVAILABLE_MESSAGE, error_code="QUEUE_UNAVAILABLE"
        ),
    ]
    await session.commit()


# ---- 讀取 ----


async def deployment_data(session: AsyncSession, deployment: Deployment) -> DeploymentData:
    version = await session.scalar(
        select(AppVersion.version).where(AppVersion.id == deployment.app_version_id)
    )
    assert version is not None  # noqa: S101 - FK RESTRICT 保證存在
    (data,) = await serialize_deployments(session, [(deployment, version)])
    return data


async def get_visible_deployment(
    session: AsyncSession, current: CurrentUser, deployment_id: uuid.UUID
) -> DeploymentDetailData:
    """單一部署（含計畫與日誌）；不存在或所屬應用看不到都回 404。"""
    deployment = await session.get(Deployment, deployment_id, populate_existing=True)
    if deployment is None:
        # 先確認權限碼（403 優先），再回 404
        await application_visibility(session, current)
        raise AppError(404, ErrorCode.NOT_FOUND, _DEPLOYMENT_NOT_FOUND)
    try:
        await visible_application(session, current, application_id=deployment.application_id)
    except AppError as exc:
        if exc.status_code == 404:
            raise AppError(404, ErrorCode.NOT_FOUND, _DEPLOYMENT_NOT_FOUND) from None
        raise
    summary = await deployment_data(session, deployment)
    return DeploymentDetailData(
        **summary.model_dump(),
        application_id=deployment.application_id,
        plan=deployment.plan,
        log=deployment.log,
    )


# ---- 部署管理中心（P5-f #78）----


async def list_visible_deployments(
    session: AsyncSession,
    current: CurrentUser,
    *,
    application_id: uuid.UUID | None,
    environment: str | None,
    status: str | None,
    triggered_by: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    page: int,
    page_size: int,
) -> tuple[list[DeploymentListItem], int]:
    """跨應用的部署列表（新到舊），只含看得到的應用；不載入 `plan`、`log`。

    `created_from` 含、`created_to` 不含，都比對部署建立時間（`created_at`）。
    """
    visibility = await application_visibility(session, current)
    rollback_version = aliased(AppVersion)
    conditions = []
    if visibility is not None:
        conditions.append(visibility)
    if application_id is not None:
        conditions.append(Deployment.application_id == application_id)
    if environment is not None:
        conditions.append(Deployment.environment == environment)
    if status is not None:
        conditions.append(Deployment.status == status)
    if triggered_by is not None:
        conditions.append(Deployment.triggered_by == triggered_by)
    if created_from is not None:
        conditions.append(Deployment.created_at >= created_from)
    if created_to is not None:
        conditions.append(Deployment.created_at < created_to)
    base = (
        select(Deployment)
        .join(Application, Application.id == Deployment.application_id)
        .where(*conditions)
    )
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.execute(
        select(
            Deployment,
            AppVersion.version,
            rollback_version.version,
            Application.code,
            Application.name,
        )
        .join(Application, Application.id == Deployment.application_id)
        .join(AppVersion, AppVersion.id == Deployment.app_version_id)
        .outerjoin(rollback_version, rollback_version.id == Deployment.rollback_from)
        .where(*conditions)
        .order_by(Deployment.created_at.desc(), Deployment.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
        .options(defer(Deployment.plan), defer(Deployment.log))
    )
    items = await serialize_deployment_items(
        session, [(d, v, rv, code, name) for d, v, rv, code, name in rows.all()]
    )
    return items, total


# ---- 重設測試資料 ----


async def _audit_reset(
    audit: AuditRecorder,
    application: Application,
    *,
    result: str,
    data: TestDataResetData | None,
    error_code: str | None,
) -> None:
    details: dict[str, Any] = {
        "result": result,
        "code": application.code,
        "test_version_id": str(application.test_version_id),
        "rows_deleted_total": data.rows_deleted_total if data else 0,
        "tables": [t.model_dump() for t in data.tables] if data else [],
    }
    if error_code is not None:
        details["error_code"] = error_code
    await audit.record("application.test_data_reset", "application", application.id, details)


def _error_code_of(response: httpx.Response) -> str:
    try:
        code = response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return f"HTTP_{response.status_code}"
    return str(code)


async def reset_test_data(
    request: Request,
    session: AsyncSession,
    audit: AuditRecorder,
    access: ApplicationAccess,
    payload: TestDataResetRequest,
) -> TestDataResetData:
    """清空測試環境資料（保留資料表結構）。順序見 API_SPEC.md。"""
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, _RESET_DENIED)
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能重設測試資料")
    application = access.application
    if payload.confirm_code != application.code:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "請輸入應用代碼確認",
            details=[{"field": "confirm_code", "message": "請輸入應用代碼確認"}],
        )
    if application.test_version_id is None:
        raise AppError(409, ErrorCode.APP_NOT_DEPLOYED, "這個應用還沒有部署到測試環境")
    await _ensure_no_deployment_in_progress(session, application.id)

    settings: Settings = request.app.state.settings
    secret = settings.runtime_internal_secret_value
    if secret is None:
        raise AppError(
            503,
            ErrorCode.RUNTIME_NOT_CONFIGURED,
            "尚未設定 RUNTIME_INTERNAL_SECRET，無法重設測試資料",
        )

    headers = {"Authorization": f"Bearer {secret}"}
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        headers["X-Request-ID"] = str(request_id)
    error_code = "RUNTIME_UNAVAILABLE"
    try:
        async with httpx.AsyncClient(
            transport=request.app.state.runtime_transport,
            base_url=settings.runtime_internal_url,
            timeout=settings.runtime_request_timeout_seconds,
        ) as client:
            response = await client.post(
                f"/runtime/internal/apps/{application.code}/test-data/reset", headers=headers
            )
        if response.status_code == 200:
            data = TestDataResetData.model_validate(response.json()["data"])
            await _audit_reset(audit, application, result="succeeded", data=data, error_code=None)
            return data
        error_code = _error_code_of(response)
        logger.warning(
            "runtime_reset_failed",
            application_id=str(application.id),
            status_code=response.status_code,
            error_code=error_code,
        )
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        # 只記例外類別，不記 URL 或密鑰
        logger.warning(
            "runtime_reset_unreachable",
            application_id=str(application.id),
            error_type=type(exc).__name__,
        )
    await _audit_reset(audit, application, result="failed", data=None, error_code=error_code)
    raise AppError(503, ErrorCode.RUNTIME_UNAVAILABLE, _RUNTIME_UNAVAILABLE)
