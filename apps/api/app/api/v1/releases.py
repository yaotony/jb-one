"""`/api/v1`：發布申請與兩段核准、正式環境手動回復（P5-e2 #77；ADR-0008、ADR-0020）。

- `GET /applications/{id}/releases/preview?version_id=`：申請前預覽（變更類型、需要誰核准、閘門）
- `POST /applications/{id}/releases`：申請發布（`{version_id, note}`）
- `GET /applications/{id}/releases`：這個應用的申請紀錄
- `GET /releases?status=&application_id=&awaiting_me=&page=`：全部申請（依應用可見性過濾）
- `GET /releases/{id}`：明細（核准紀錄、閘門快照、版本比較、部署）
- `POST /releases/{id}/approve`／`reject`／`cancel`：核准（意見選填）、退回（意見必填）、
  取消（申請者）
- `GET /applications/{id}/environments/production/rollback-preview?to=`：回復預覽
- `POST /applications/{id}/environments/production/rollback`：手動回復（`{to_version_id, reason}`）

**只接受使用者的 access token**（`CurrentUserDep`）：沒有內部簽章、服務 token 或 Agent 的入口，
AI 不能申請、核准或回復（ADR-0008、規格 12.2 第 9 條）。最後一段核准後交給 worker
（`jb_one.run_release`，只帶 release_request_id；worker 自己再確認申請已核准）；手動回復建立
`queued` 的正式回復部署後交給 worker（`jb_one.run_production_rollback`，只接受 `triggered_by=user`
的 queued 回復部署）。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, CurrentUserDep
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.schemas.application import DeploymentData
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.release import (
    ProductionRollbackRequest,
    ReleaseApproveRequest,
    ReleaseCreate,
    ReleaseData,
    ReleaseDetailData,
    ReleasePreviewData,
    ReleaseRejectRequest,
    ReleaseStatus,
    RollbackPreviewData,
)
from app.services.applications import visible_application
from app.services.audit import AuditRecorder, client_ip, get_audit_recorder
from app.services.deployments import (
    QUEUE_UNAVAILABLE_MESSAGE,
    deployment_data,
    mark_queue_unavailable,
)
from app.services.production_rollback import rollback_preview
from app.services.releases import (
    RELEASE_QUEUE_UNAVAILABLE_MESSAGE,
    ReleaseOutcome,
    RequestMeta,
    approve_release,
    cancel_release,
    create_release,
    list_releases,
    mark_enqueue_failed,
    preview_release,
    reject_release,
    release_detail,
    visible_release,
)
from app.services.task_events import publish_events

logger = get_logger(__name__)

router = APIRouter(tags=["releases"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _meta(request: Request) -> RequestMeta:
    request_id = getattr(request.state, "request_id", None)
    return RequestMeta(ip=client_ip(request), request_id=str(request_id) if request_id else None)


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _enqueue_release(request: Request, release_id: uuid.UUID) -> None:
    """交給 worker；測試可用 `app.state.enqueue_release` 換掉（與部署相同做法）。"""
    enqueue = getattr(request.app.state, "enqueue_release", None)
    if enqueue is None:
        from jb_one_worker.release_tasks import enqueue_release

        enqueue = enqueue_release
    enqueue(release_id)


def _enqueue_rollback(request: Request, deployment_id: uuid.UUID) -> None:
    enqueue = getattr(request.app.state, "enqueue_production_rollback", None)
    if enqueue is None:
        from jb_one_worker.release_tasks import enqueue_production_rollback

        enqueue = enqueue_production_rollback
    enqueue(deployment_id)


async def _finish(
    request: Request, session: AsyncSession, current: CurrentUser, outcome: ReleaseOutcome
) -> ReleaseDetailData:
    """commit 之後：推 SSE、需要時交給 worker，回傳最新的明細。"""
    redis = request.app.state.redis.client
    await publish_events(redis, outcome.sse_events)
    release_id = outcome.release.id
    if outcome.enqueue:
        try:
            _enqueue_release(request, release_id)
        except Exception:
            logger.exception("release_enqueue_failed", release_request_id=str(release_id))
            await publish_events(redis, await mark_enqueue_failed(session, release_id))
            raise AppError(
                503, ErrorCode.SERVICE_UNAVAILABLE, RELEASE_QUEUE_UNAVAILABLE_MESSAGE
            ) from None
    release, _ = await visible_release(session, current, release_id)
    return await release_detail(session, current, release)


# ---- 申請 ----


@router.get(
    "/applications/{application_id}/releases/preview",
    response_model=SuccessResponse[ReleasePreviewData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def preview_application_release(
    application_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    version_id: Annotated[uuid.UUID, Query()],
) -> SuccessResponse[ReleasePreviewData]:
    """申請發布前的預覽：變更類型、需要誰核准、每一項閘門的結果（不建立任何資料）。

    runtime 無法使用時 `schema_check` 為 null、`can_request` 為 false。
    """
    access = await visible_application(session, current, application_id=application_id)
    data = await preview_release(
        session,
        _settings(request),
        request.app.state.runtime_transport,
        current,
        access,
        version_id,
        request_id=_meta(request).request_id,
    )
    return SuccessResponse(data=data)


@router.post(
    "/applications/{application_id}/releases",
    status_code=201,
    response_model=SuccessResponse[ReleaseDetailData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def create_application_release(
    application_id: uuid.UUID,
    payload: ReleaseCreate,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
) -> SuccessResponse[ReleaseDetailData]:
    """申請把一個版本發布到正式環境（Project 成員或 `applications.manage`）。

    錯誤：看不到應用 404、不是成員 403、版本不屬於應用 422、已退回的版本 409、同應用有進行中的
    申請 409 `RELEASE_IN_PROGRESS`、閘門沒過 409（`RELEASE_GATE_FAILED`、
    `SERVICE_MIGRATION_UNSUPPORTED`、`SECRETS_NOT_CONFIGURED`，details 列出未通過的項目）、
    正式環境會擋下 409 `RELEASE_SCHEMA_BLOCKED`、runtime 無法使用 503。
    申請者是 Project owner 時 owner 階段自動通過；`dsl_only` 會直接開始部署。
    """
    access = await visible_application(session, current, application_id=application_id)
    outcome = await create_release(
        session,
        _settings(request),
        request.app.state.runtime_transport,
        current,
        access,
        payload.version_id,
        payload.note,
        _meta(request),
    )
    return SuccessResponse(data=await _finish(request, session, current, outcome))


@router.get(
    "/applications/{application_id}/releases",
    response_model=SuccessResponse[list[ReleaseData]],
    responses=_errors(401, 403, 404, 422),
)
async def list_application_releases(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessResponse[list[ReleaseData]]:
    """這個應用的發布申請（新到舊）；看得到應用就能看。"""
    await visible_application(session, current, application_id=application_id)
    items, total = await list_releases(
        session, current, application_id=application_id, page=page, page_size=page_size
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get(
    "/releases",
    response_model=SuccessResponse[list[ReleaseData]],
    responses=_errors(401, 403, 422),
)
async def list_all_releases(
    current: CurrentUserDep,
    session: SessionDep,
    status: Annotated[ReleaseStatus | None, Query()] = None,
    application_id: Annotated[uuid.UUID | None, Query()] = None,
    awaiting_me: Annotated[bool, Query(description="只列待我核准的申請")] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessResponse[list[ReleaseData]]:
    """全部發布申請，依應用可見性過濾（`applications.read`：IT Admin、Auditor 看全部）。"""
    items, total = await list_releases(
        session,
        current,
        application_id=application_id,
        status=status,
        awaiting_me=awaiting_me,
        page=page,
        page_size=page_size,
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get(
    "/releases/{release_id}",
    response_model=SuccessResponse[ReleaseDetailData],
    responses=_errors(401, 403, 404),
)
async def get_release(
    release_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[ReleaseDetailData]:
    release, _ = await visible_release(session, current, release_id)
    return SuccessResponse(data=await release_detail(session, current, release))


# ---- 核准、退回、取消 ----


@router.post(
    "/releases/{release_id}/approve",
    response_model=SuccessResponse[ReleaseDetailData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def approve(
    release_id: uuid.UUID,
    payload: ReleaseApproveRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
) -> SuccessResponse[ReleaseDetailData]:
    """核准目前的階段（意見選填）。最後一段核准時再檢查閘門，通過後交給 worker 部署。

    不符合核准資格 403、順序錯誤或狀態不對 409 `RELEASE_INVALID_TRANSITION`、閘門沒過 409、
    看不到 404、佇列無法使用 503（申請轉 failed）。
    """
    outcome = await approve_release(
        session, _settings(request), current, release_id, payload.comment, _meta(request)
    )
    return SuccessResponse(data=await _finish(request, session, current, outcome))


@router.post(
    "/releases/{release_id}/reject",
    response_model=SuccessResponse[ReleaseDetailData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def reject(
    release_id: uuid.UUID,
    payload: ReleaseRejectRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
) -> SuccessResponse[ReleaseDetailData]:
    """退回（意見必填）；資格與核准相同。退回後不能再核准。"""
    outcome = await reject_release(session, current, release_id, payload.comment, _meta(request))
    return SuccessResponse(data=await _finish(request, session, current, outcome))


@router.post(
    "/releases/{release_id}/cancel",
    response_model=SuccessResponse[ReleaseDetailData],
    responses=_errors(401, 403, 404, 409),
)
async def cancel(
    release_id: uuid.UUID, request: Request, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[ReleaseDetailData]:
    """申請者在核准完成前取消（`pending`、`owner_approved`）；其他人 403、其他狀態 409。"""
    outcome = await cancel_release(session, current, release_id, _meta(request))
    return SuccessResponse(data=await _finish(request, session, current, outcome))


# ---- 正式環境的手動回復 ----


@router.get(
    "/applications/{application_id}/environments/production/rollback-preview",
    response_model=SuccessResponse[RollbackPreviewData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def preview_production_rollback(
    application_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    to: Annotated[uuid.UUID, Query(description="回復目標的版本 id")],
) -> SuccessResponse[RollbackPreviewData]:
    """回復預覽：runtime 以 environment=production dry-run（會保留哪些欄位、是否被擋下）與
    程式碼服務的 image digest 差異。權限與錯誤同回復本身。"""
    access = await visible_application(session, current, application_id=application_id)
    data = await rollback_preview(
        session,
        _settings(request),
        request.app.state.runtime_transport,
        access,
        to,
        request_id=_meta(request).request_id,
    )
    return SuccessResponse(data=data)


@router.post(
    "/applications/{application_id}/environments/production/rollback",
    status_code=202,
    response_model=SuccessResponse[DeploymentData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def rollback_production_environment(
    application_id: uuid.UUID,
    payload: ProductionRollbackRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[DeploymentData]:
    """把正式環境切回曾經部署成功過的版本（Project owner 或 `applications.manage`；原因必填）。

    建立一筆 `triggered_by=user`、`rollback_from`＝目前正式版本的部署並交給 worker（回 202，用
    `GET /deployments/{id}` 輪詢）：先備份、再 dry-run、再套用與切換（P5-e1 的
    `rollback_production`）。成功後原本 `deployed` 的發布申請改成 `rolled_back`。
    錯誤：不是 owner 或管理者 403、還沒發布 409 `APP_NOT_DEPLOYED`、目標就是目前版本或從沒在正式
    環境成功過 409、版本不屬於應用 422、有正式部署進行中 409 `DEPLOYMENT_IN_PROGRESS`。
    """
    from jb_one_worker.production import create_production_rollback

    access = await visible_application(session, current, application_id=application_id)
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, "只有專案 owner 或應用管理者可以回復正式環境")
    from_version_id = access.application.current_version_id
    deployment = await create_production_rollback(
        session,
        application_id,
        payload.to_version_id,
        triggered_by="user",
        reason=payload.reason,
        actor_id=current.user.id,
    )
    await audit.record(
        "application.production_rollback_requested",
        "application",
        application_id,
        {
            "deployment_id": str(deployment.id),
            "to_app_version_id": str(payload.to_version_id),
            "from_app_version_id": str(from_version_id) if from_version_id else None,
            "reason": payload.reason,
        },
    )
    try:
        _enqueue_rollback(request, deployment.id)
    except Exception:
        logger.exception("production_rollback_enqueue_failed", deployment_id=str(deployment.id))
        await mark_queue_unavailable(session, deployment)
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, QUEUE_UNAVAILABLE_MESSAGE) from None
    await session.refresh(deployment)
    return SuccessResponse(data=await deployment_data(session, deployment))
