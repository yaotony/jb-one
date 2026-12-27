"""`/api/v1`：測試環境回復、版本比較、舊的正式發布端點（410）、應用憑證（P4-f #54）。

- 回復：`POST /applications/{id}/environments/test/rollback`（Project owner 或
  `applications.manage`）建立一筆 `rollback_from` 的部署（#82 的部署流程，含程式碼服務 container）。
- 版本比較：`GET /applications/{id}/versions/compare?from=&to=`（看得到應用就能比）。
- 舊的正式發布端點：`POST /applications/{id}/publish` 固定 410 `PUBLISH_ENDPOINT_REMOVED`
  （P5-e2 #77 起改用發布申請 `POST /applications/{id}/releases`，見 `releases.py`）。
- 應用憑證：`GET|PUT /applications/{id}/secrets?environment=test|production`（預設 `test`，
  P5-e1 #139）；回應只有名稱與是否已設定，沒有值。

正式環境的部署只由發布申請核准後的 worker 觸發（ADR-0008）；正式環境的手動回復在 `releases.py`。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.schemas.application import (
    AppSecretsData,
    AppSecretsUpdate,
    DeploymentCreate,
    DeploymentData,
    RollbackRequest,
    SecretEnvironment,
    VersionCompareData,
)
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services.app_secrets import (
    dispatch_resume,
    get_app_secrets,
    mark_resume_failed,
    update_app_secrets,
)
from app.services.applications import visible_application
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.deployments import (
    QUEUE_UNAVAILABLE_MESSAGE,
    create_deployment,
    deployment_data,
    mark_queue_unavailable,
)
from app.services.task_events import publish_events
from app.services.version_compare import compare_versions

logger = get_logger(__name__)

router = APIRouter(tags=["applications"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

PUBLISH_MESSAGE = (
    "這個端點已移除：正式發布改用發布申請（POST /api/v1/applications/{id}/releases），"
    "經 Project owner（與 IT Admin）核准後才會部署（ADR-0008）"
)


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _enqueue_deployment(request: Request, deployment_id: uuid.UUID) -> None:
    enqueue = getattr(request.app.state, "enqueue_deployment", None)
    if enqueue is None:
        from jb_one_worker.deploy_tasks import enqueue_deployment

        enqueue = enqueue_deployment
    enqueue(deployment_id)


@router.post(
    "/applications/{application_id}/environments/test/rollback",
    status_code=202,
    response_model=SuccessResponse[DeploymentData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def rollback_test_environment(
    application_id: uuid.UUID,
    payload: RollbackRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[DeploymentData]:
    """把測試環境切回指定的版本（Project owner 或 `applications.manage`）。

    建立一筆 `rollback_from`＝目前測試版本的部署並交給 worker（回 202，用 `GET /deployments/{id}`
    輪詢）；worker 重新啟動該版本的程式碼服務 container、健康檢查通過後才切換測試版本。
    沒有測試版本或目標就是目前版本 409、已退回的版本 409、有部署進行中 409
    `DEPLOYMENT_IN_PROGRESS`、版本不屬於這個應用 422。
    """
    access = await visible_application(session, current, application_id=application_id)
    from_version_id = access.application.test_version_id
    superseded: list[Any] = []
    deployment = await create_deployment(
        session,
        current,
        access,
        DeploymentCreate(app_version_id=payload.app_version_id),
        rollback=True,
        events_out=superseded,
    )
    await publish_events(request.app.state.redis.client, superseded)
    await audit.record(
        "application.rollback_requested",
        "application",
        application_id,
        {
            "deployment_id": str(deployment.id),
            "to_app_version_id": str(payload.app_version_id),
            "from_app_version_id": str(from_version_id) if from_version_id else None,
            "automatic": False,
        },
    )
    try:
        _enqueue_deployment(request, deployment.id)
    except Exception:
        logger.exception("rollback_enqueue_failed", deployment_id=str(deployment.id))
        await mark_queue_unavailable(session, deployment)
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, QUEUE_UNAVAILABLE_MESSAGE) from None
    await session.refresh(deployment)
    return SuccessResponse(data=await deployment_data(session, deployment))


@router.get(
    "/applications/{application_id}/versions/compare",
    response_model=SuccessResponse[VersionCompareData],
    responses=_errors(401, 403, 404, 422, 503),
)
async def compare_application_versions(
    application_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    from_id: Annotated[uuid.UUID, Query(alias="from")],
    to_id: Annotated[uuid.UUID, Query(alias="to")],
) -> SuccessResponse[VersionCompareData]:
    """比較兩個版本：每個程式碼服務的 image digest 與檔案差異（兩版 `git_commit_hash` 之間），
    以及兩版 DSL 的 JSON 差異。版本不屬於這個應用 422；需要讀 repo 但 Gitea 未設定 503。
    """
    access = await visible_application(session, current, application_id=application_id)
    data = await compare_versions(session, access, request.app.state.git_client, from_id, to_id)
    return SuccessResponse(data=data)


@router.post(
    "/applications/{application_id}/publish",
    status_code=410,
    response_model=ErrorResponse,
    responses=_errors(401, 403, 404, 410),
    deprecated=True,
)
async def publish_application(
    application_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> ErrorResponse:
    """已移除（P5-e2 #77）：固定回 410 `PUBLISH_ENDPOINT_REMOVED`，改用發布申請。"""
    await visible_application(session, current, application_id=application_id)
    raise AppError(410, ErrorCode.PUBLISH_ENDPOINT_REMOVED, PUBLISH_MESSAGE)


@router.get(
    "/applications/{application_id}/secrets",
    response_model=SuccessResponse[AppSecretsData],
    responses=_errors(401, 403, 404),
)
async def list_application_secrets(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    environment: SecretEnvironment = "test",
) -> SuccessResponse[AppSecretsData]:
    """應用憑證的名稱、需要它的服務、是否已設定（**不回值**）；`environment` 預設 `test`。

    Project owner、`applications.manage` 或 `app_secrets.manage` 可以看。
    """
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await get_app_secrets(session, current, access, environment))


@router.put(
    "/applications/{application_id}/secrets",
    response_model=SuccessResponse[AppSecretsData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_application_secrets(
    application_id: uuid.UUID,
    payload: AppSecretsUpdate,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
    environment: SecretEnvironment = "test",
) -> SuccessResponse[AppSecretsData]:
    """設定（值）或刪除（`null`）某個環境的應用憑證（`environment` 預設 `test`）；只有
    `app_secrets.manage`（IT Admin）可以改。

    值加密後存放，回應與稽核只有名稱。需要的憑證補齊後，停在「等待憑證」的部署（同一個環境）
    自動重新排入（AI 任務在等的就讓任務接續）。
    """
    access = await visible_application(session, current, application_id=application_id)
    plan = await update_app_secrets(
        session, audit, current, access, request.app.state.secret_cipher, payload, environment
    )
    await publish_events(request.app.state.redis.client, plan.events)

    def enqueue_task(task_id: uuid.UUID) -> None:
        from app.services.clarification import enqueue_agent_task

        enqueue_agent_task(request, task_id)

    failed = dispatch_resume(
        plan,
        enqueue_task=enqueue_task,
        enqueue_deployment=lambda deployment_id: _enqueue_deployment(request, deployment_id),
    )
    if failed:
        await mark_resume_failed(session, failed)
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await get_app_secrets(session, current, access, environment))
