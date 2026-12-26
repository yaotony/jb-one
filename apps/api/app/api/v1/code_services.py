"""`/api/v1`：程式碼服務、建置、日誌、diff（P4-c #51）。

- 讀（看得到 Application：Project 成員或 applications.read）：
  `GET /applications/{id}/services`、`GET /services/{id}`、`GET /services/{id}/builds`、
  `GET /builds/{id}`、`GET /builds/{id}/log`、`GET /builds/{id}/diff`。
- 管理（再加上 Project owner 或 applications.manage）：
  `POST /services/{id}/builds`（手動建置，指定分支）、`POST /builds/{id}/retry`、
  `POST /applications/{id}/services/sync`（依 manifest 建立服務清單）、
  `POST /services/{id}/pull-requests/{number}/comments`（對 AI 開的 PR 留意見，
  轉成 Agent 的修改指令；#53）。

看不到回 404（不透露服務或建置是否存在），兩個權限碼都沒有回 403，看得到但不能管理回 403。
建置本身在 sandbox-worker 執行（`jb_one_worker.build_tasks`）；這裡只建 `queued` 的紀錄並排入佇列。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.build_settings import BuildLogSettings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, Application, CodeService, CodeServiceBuild
from app.models.code_service import TERMINAL_BUILD_STATUSES
from app.schemas.code_service import (
    BuildData,
    BuildDiffData,
    BuildLogData,
    BuildSummaryData,
    CodeServiceData,
    PullRequestCommentData,
    PullRequestCommentRequest,
    SyncServicesRequest,
    TriggerBuildRequest,
)
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services.applications import ApplicationAccess, visible_application
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.code_service_builds import emit_build_event, transition
from app.services.code_services import (
    BuildAccess,
    build_diff,
    create_build,
    read_build_log,
    serialize_build,
    serialize_builds,
    serialize_services,
    sync_services_from_manifest,
    visible_build,
    visible_service,
)
from app.services.contract_confirmation import dispatch_code_stages
from app.services.project_scope import ARCHIVED
from app.services.pull_request_comments import request_revision
from app.services.task_events import publish_events
from jb_one_git import GitClient, GitError, GitNotFoundError

logger = get_logger(__name__)

router = APIRouter(tags=["code-services"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

PAGE_SIZE_MAX = 100
# 超過這個時間還沒結束的建置視為卡住（遠大於建置＋兩組檢查的時限總和），可以重試
STALE_BUILD_SECONDS = 2 * 3600
_QUEUE_UNAVAILABLE = "建置佇列暫時無法使用，建置沒有開始；請稍後重試"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _build_settings(request: Request) -> BuildLogSettings:
    settings: BuildLogSettings = request.app.state.build_settings
    return settings


def _git(request: Request) -> GitClient:
    git: GitClient | None = request.app.state.git_client
    if git is None:
        raise AppError(
            503,
            ErrorCode.GIT_NOT_CONFIGURED,
            "尚未設定 Gitea（GITEA_URL、GITEA_ADMIN_TOKEN），無法讀取應用 repo",
        )
    return git


def _require_manage(access: ApplicationAccess, action: str) -> None:
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, f"只有專案 owner 或應用管理者可以{action}")
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, f"已封存的專案不能{action}")


def _repo(access: ApplicationAccess) -> str:
    repo = access.application.gitea_repo
    if repo is None:
        raise AppError(
            409, ErrorCode.CONFLICT, "應用 repo 還沒建立完成；請先到應用頁重新建立應用 repo"
        )
    return repo


def _enqueue(request: Request, build_id: uuid.UUID) -> None:
    """交給 sandbox 佇列；測試可用 `app.state.enqueue_build` 換掉。"""
    enqueue = getattr(request.app.state, "enqueue_build", None)
    if enqueue is None:
        from jb_one_worker.build_tasks import enqueue_build

        enqueue = enqueue_build
    enqueue(build_id)


async def _dispatch(
    request: Request, session: AsyncSession, build: CodeServiceBuild, service: CodeService
) -> None:
    """排入 sandbox 佇列；佇列不可用時把建置標成 failed 並回 503。"""
    try:
        _enqueue(request, build.id)
    except Exception:
        logger.exception("build_enqueue_failed", build_id=str(build.id))
        await session.refresh(build)
        if build.status == "queued":
            transition(build, "failed")
            build.error_code = "QUEUE_UNAVAILABLE"
            build.error_message = _QUEUE_UNAVAILABLE
            application = await session.get(Application, service.application_id)
            assert application is not None  # noqa: S101 - FK CASCADE 保證存在
            event = await emit_build_event(session, build, service, application, "build.failed")
            await session.commit()
            await publish_events(request.app.state.redis.client, [event])
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, _QUEUE_UNAVAILABLE) from None


async def _build_response(
    request: Request, session: AsyncSession, current: CurrentUserDep, build_id: uuid.UUID
) -> BuildData:
    # eager 模式（測試）下建置已在別的 session 跑完：重新讀這一列；
    # 不用 expire_all（會讓 current.user 失效）
    await session.get(CodeServiceBuild, build_id, populate_existing=True)
    found = await visible_build(session, current, build_id)
    return await serialize_build(session, found, _build_settings(request))


# ---- 服務 ----


@router.get(
    "/applications/{application_id}/services",
    response_model=SuccessResponse[list[CodeServiceData]],
    responses=_errors(401, 403, 404),
)
async def list_services(
    application_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[list[CodeServiceData]]:
    """應用的程式碼服務（依名稱排序），含每個服務最近一次建置的摘要。"""
    access = await visible_application(session, current, application_id=application_id)
    rows = await session.scalars(
        select(CodeService)
        .where(CodeService.application_id == access.application.id)
        .order_by(CodeService.name)
    )
    return SuccessResponse(data=await serialize_services(session, rows.all(), access))


@router.post(
    "/applications/{application_id}/services/sync",
    response_model=SuccessResponse[list[CodeServiceData]],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def sync_services(
    application_id: uuid.UUID,
    payload: SyncServicesRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[list[CodeServiceData]]:
    """讀分支（預設 main）上的 `jb-one.manifest.json`，建立或更新服務清單。

    manifest 沒列到的既有服務不動。
    """
    access = await visible_application(session, current, application_id=application_id)
    _require_manage(access, "同步程式碼服務")
    repo = _repo(access)
    created = await sync_services_from_manifest(
        session, _git(request), repo, access.application.id, payload.branch
    )
    await session.commit()
    await audit.record(
        "code_service.sync",
        "application",
        access.application.id,
        {"branch": payload.branch, "created": created},
    )
    rows = await session.scalars(
        select(CodeService)
        .where(CodeService.application_id == access.application.id)
        .order_by(CodeService.name)
    )
    return SuccessResponse(data=await serialize_services(session, rows.all(), access))


@router.get(
    "/services/{service_id}",
    response_model=SuccessResponse[CodeServiceData],
    responses=_errors(401, 403, 404),
)
async def get_service(
    service_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[CodeServiceData]:
    found = await visible_service(session, current, service_id)
    (data,) = await serialize_services(session, [found.service], found.access)
    return SuccessResponse(data=data)


@router.get(
    "/services/{service_id}/builds",
    response_model=SuccessResponse[list[BuildSummaryData]],
    responses=_errors(401, 403, 404),
)
async def list_builds(
    service_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[BuildSummaryData]]:
    """建置歷史（新到舊）；不含每項檢查的細節（看 `GET /builds/{id}`）。"""
    found = await visible_service(session, current, service_id)
    base = select(CodeServiceBuild).where(CodeServiceBuild.service_id == found.service.id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.scalars(
        base.order_by(CodeServiceBuild.created_at.desc(), CodeServiceBuild.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = await serialize_builds(session, rows.all())
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.post(
    "/services/{service_id}/builds",
    status_code=202,
    response_model=SuccessResponse[BuildData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def trigger_build(
    service_id: uuid.UUID,
    payload: TriggerBuildRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[BuildData]:
    """手動建置指定分支的最新 commit（trigger=manual）。回 202；進度看 SSE 的 build.* 事件。"""
    found = await visible_service(session, current, service_id)
    _require_manage(found.access, "觸發建置")
    if found.service.status != "active":
        raise AppError(409, ErrorCode.CONFLICT, "已封存的程式碼服務不能建置")
    repo = _repo(found.access)
    try:
        commit = await _git(request).resolve_ref(repo, payload.branch)
    except GitNotFoundError:
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, f"應用 repo 沒有分支 {payload.branch}"
        ) from None
    except GitError as exc:
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, exc.message) from None
    build = await create_build(
        session,
        found.service,
        trigger="manual",
        branch=payload.branch,
        commit=commit,
        triggered_by=current.user.id,
    )
    await session.commit()
    await audit.record(
        "code_service.build.trigger",
        "code_service_build",
        build.id,
        {"service": found.service.name, "branch": payload.branch, "commit": commit},
    )
    await _dispatch(request, session, build, found.service)
    return SuccessResponse(data=await _build_response(request, session, current, build.id))


# ---- 建置 ----


@router.get(
    "/builds/{build_id}",
    response_model=SuccessResponse[BuildData],
    responses=_errors(401, 403, 404),
)
async def get_build(
    build_id: uuid.UUID, request: Request, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[BuildData]:
    """建置詳情：每項檢查的結果（checks）、image digest、耗時、失敗原因。"""
    found = await visible_build(session, current, build_id)
    return SuccessResponse(data=await serialize_build(session, found, _build_settings(request)))


@router.get(
    "/builds/{build_id}/log",
    response_model=SuccessResponse[BuildLogData],
    responses=_errors(401, 403, 404),
)
async def get_build_log(
    build_id: uuid.UUID, request: Request, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[BuildLogData]:
    """建置日誌（已遮掉秘密）；太長時只回結尾 `BUILD_LOG_TAIL_BYTES`。"""
    found = await visible_build(session, current, build_id)
    return SuccessResponse(data=read_build_log(found.build, _build_settings(request)))


@router.get(
    "/builds/{build_id}/diff",
    response_model=SuccessResponse[BuildDiffData],
    responses=_errors(401, 403, 404, 409, 503),
)
async def get_build_diff(
    build_id: uuid.UUID, request: Request, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[BuildDiffData]:
    """有 PR 時回 PR 的 diff；沒有時回這次建置的 commit 與 main 目前內容的差異。"""
    found: BuildAccess = await visible_build(session, current, build_id)
    repo = _repo(found.access)
    return SuccessResponse(data=await build_diff(_git(request), repo, found.build))


@router.post(
    "/builds/{build_id}/retry",
    status_code=202,
    response_model=SuccessResponse[BuildData],
    responses=_errors(401, 403, 404, 409, 503),
)
async def retry_build(
    build_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[BuildData]:
    """重建同一個 commit（attempt＋1）；回新的建置。

    可以重試的：`failed`，或超過 `STALE_BUILD_SECONDS` 還沒結束的建置（sandbox-worker 中途當掉
    留下的；先把它標成 failed `STALE_BUILD`）。
    """
    found = await visible_build(session, current, build_id)
    _require_manage(found.access, "重試建置")
    stale = found.build.status not in TERMINAL_BUILD_STATUSES and (
        datetime.now(UTC) - found.build.created_at > timedelta(seconds=STALE_BUILD_SECONDS)
    )
    if found.build.status != "failed" and not stale:
        raise AppError(409, ErrorCode.CONFLICT, "只有失敗（或卡住超過 2 小時）的建置可以重試")
    if found.service.status != "active":
        raise AppError(409, ErrorCode.CONFLICT, "已封存的程式碼服務不能建置")
    _repo(found.access)
    previous = found.build
    if stale:
        if previous.status == "queued":
            transition(previous, "building")
        transition(previous, "failed")
        previous.error_code = "STALE_BUILD"
        previous.error_message = (
            "建置超過 2 小時沒有結束（sandbox-worker 可能中途停止），已標為失敗"
        )
        previous.finished_at = datetime.now(UTC)
    build = await create_build(
        session,
        found.service,
        trigger=previous.trigger,
        branch=previous.git_branch,
        commit=previous.git_commit,
        pr_number=previous.pr_number,
        task_id=previous.task_id,
        triggered_by=current.user.id,
        attempt=previous.attempt + 1,
        retry_of=previous.id,
    )
    await session.commit()
    await audit.record(
        "code_service.build.retry",
        "code_service_build",
        build.id,
        {"service": found.service.name, "retry_of": previous.id, "attempt": build.attempt},
    )
    await _dispatch(request, session, build, found.service)
    return SuccessResponse(data=await _build_response(request, session, current, build.id))


# ---- PR 意見（#53）----


@router.post(
    "/services/{service_id}/pull-requests/{pr_number}/comments",
    status_code=202,
    response_model=SuccessResponse[PullRequestCommentData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def comment_pull_request(
    service_id: uuid.UUID,
    pr_number: Annotated[int, Path(ge=1)],
    payload: PullRequestCommentRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[PullRequestCommentData]:
    """對 AI 開的 PR 留意見：留言到 Gitea，並把意見交給該服務的 Agent 再修一輪
    （新 commit、重跑檢查）。

    任務要停在「建置通過、待合併」或失敗（例如需要人處理）；正在執行回 409。回 202，進度看 SSE。
    """
    found = await visible_service(session, current, service_id)
    _require_manage(found.access, "對 PR 留意見")
    revision = await request_revision(
        session,
        found,
        pr_number,
        payload.body,
        author=current.user.username,
        git=_git(request),
    )
    parent_id, stage = revision.parent.id, revision.stage.stage or ""
    await session.commit()
    await publish_events(request.app.state.redis.client, revision.events)
    await audit.record(
        "code_service.pr_comment",
        "code_service",
        found.service.id,
        {
            "service": found.service.name,
            "pr_number": pr_number,
            "task_id": parent_id,
            "stage": stage,
            "revision_id": revision.revision_id,
            "gitea_comment_id": revision.comment_id,
        },
    )
    await dispatch_code_stages(request, session, parent_id)
    status = await session.scalar(select(AgentTask.status).where(AgentTask.id == parent_id))
    return SuccessResponse(
        data=PullRequestCommentData(
            service_id=found.service.id,
            pr_number=pr_number,
            task_id=parent_id,
            stage=stage,
            revision_id=revision.revision_id,
            gitea_comment_id=revision.comment_id,
            task_status=str(status),
        )
    )
