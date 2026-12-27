"""`/api/v1`：Application、版本、部署、應用 repo（P4-a #47）、應用程式中心與應用角色指派（#81）、
部署到測試環境與重設測試資料（#82）。

可見性見 `services/applications.py`：看不到回 404，兩個權限碼（projects.read、applications.read）
都沒有回 403。Agent token 不出現在任何回應。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.timezone import TAIPEI
from app.models import Application, AppVersion, Deployment, Project, User
from app.schemas.application import (
    ApplicationData,
    ApplicationUpdate,
    AppRoleAssignmentsData,
    AppRoleAssignmentsReplace,
    AppVersionData,
    AppVersionDetailData,
    DeploymentCreate,
    DeploymentData,
    DeploymentDetailData,
    DeploymentEnvironment,
    DeploymentListItem,
    DeploymentStatus,
    DeploymentTrigger,
    TestDataResetData,
    TestDataResetRequest,
)
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services.app_roles import (
    ensure_not_archived,
    get_role_assignments,
    replace_role_assignments,
)
from app.services.applications import (
    NOT_CONFIGURED_CODE,
    accesses_for,
    application_visibility,
    my_application_ids,
    provision_with_audit,
    published_with_default_role,
    serialize_application,
    serialize_applications,
    serialize_deployments,
    serialize_versions,
    visible_application,
)
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.deployments import (
    QUEUE_UNAVAILABLE_MESSAGE,
    create_deployment,
    deployment_data,
    get_visible_deployment,
    list_visible_deployments,
    mark_queue_unavailable,
    reset_test_data,
)
from app.services.project_scope import ARCHIVED
from app.services.task_events import publish_events

logger = get_logger(__name__)

router = APIRouter(tags=["applications"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

PAGE_SIZE_MAX = 100
SEARCH_MAX_LENGTH = 100
_MANAGE_DENIED = "只有專案 owner 或應用管理者可以修改應用"
_ROLES_MANAGE_DENIED = "只有專案 owner 或應用管理者可以指派應用角色"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


@router.get(
    "/applications",
    response_model=SuccessResponse[list[ApplicationData]],
    responses=_errors(401, 403, 422),
)
async def list_applications(
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
    q: Annotated[str | None, Query(max_length=SEARCH_MAX_LENGTH)] = None,
    department_id: uuid.UUID | None = None,
    status: Literal["draft", "testing", "published"] | None = None,
    published: Annotated[
        bool | None,
        Query(description="true 只列已發布到正式環境的應用，false 只列尚未發布的（P5-f #78）"),
    ] = None,
    mine: bool = False,
) -> SuccessResponse[list[ApplicationData]]:
    """應用程式中心列表（依 `updated_at` 新到舊）。

    只列目前使用者看得到的應用；`q` 比對名稱或代碼（不分大小寫）；
    `mine=true` 只列「我的應用」：自己有應用角色指派的應用，加上已發布、而且正式版本有 DSL 預設角色
    的應用（P5-e1 #139；這些應用所有人都能使用，所以即使看不到所屬 Project 也列出）。
    """
    visibility = await application_visibility(session, current)
    stmt = select(Application, Project).join(Project, Project.id == Application.project_id)
    if mine:
        stmt = stmt.where(await my_application_ids(session, current))
        if visibility is not None:
            stmt = stmt.where(or_(visibility, published_with_default_role()))
    elif visibility is not None:
        stmt = stmt.where(visibility)
    if q is not None and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        stmt = stmt.where(
            Application.name.ilike(pattern, escape="\\")
            | Application.code.ilike(pattern, escape="\\")
        )
    if department_id is not None:
        stmt = stmt.where(Application.department_id == department_id)
    if status is not None:
        stmt = stmt.where(Application.status == status)
    if published is not None:
        stmt = stmt.where(
            Application.current_version_id.is_not(None)
            if published
            else Application.current_version_id.is_(None)
        )
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(
        stmt.order_by(Application.updated_at.desc(), Application.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    accesses = await accesses_for(session, current, [(a, p) for a, p in rows.all()])
    items = await serialize_applications(session, accesses)
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get(
    "/projects/{project_id}/application",
    response_model=SuccessResponse[ApplicationData],
    responses=_errors(401, 403, 404),
)
async def get_project_application(
    project_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[ApplicationData]:
    """Project 的 Application（一對一，ADR-0003）。"""
    access = await visible_application(session, current, project_id=project_id)
    return SuccessResponse(data=await serialize_application(session, access))


@router.get(
    "/applications/{application_id}",
    response_model=SuccessResponse[ApplicationData],
    responses=_errors(401, 403, 404),
)
async def get_application(
    application_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[ApplicationData]:
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await serialize_application(session, access))


@router.patch(
    "/applications/{application_id}",
    response_model=SuccessResponse[ApplicationData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_application(
    application_id: uuid.UUID,
    payload: ApplicationUpdate,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ApplicationData]:
    """修改應用名稱與負責人（`owner_id` 或 `owner_employee_no` 擇一）。

    Project owner 或 `applications.manage`；已封存的專案不能修改；
    負責人必須存在且啟用中。沒有變更就不寫入、不留稽核。
    """
    access = await visible_application(session, current, application_id=application_id)
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, _MANAGE_DENIED)
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能修改應用")
    application = access.application
    new_owner: User | None = None
    if payload.owner_id is not None or payload.owner_employee_no is not None:
        if payload.owner_id is not None:
            new_owner = await session.get(User, payload.owner_id)
            field = "owner_id"
        else:
            new_owner = await session.scalar(
                select(User).where(User.employee_no == payload.owner_employee_no)
            )
            field = "owner_employee_no"
        if new_owner is None:
            raise AppError(
                422,
                ErrorCode.VALIDATION_ERROR,
                "找不到這位使用者",
                details=[{"field": field, "message": "找不到這位使用者"}],
            )
        if new_owner.status != "active":
            raise AppError(409, ErrorCode.CONFLICT, "停用的使用者不能當負責人")

    changes: dict[str, Any] = {}
    if payload.name is not None and payload.name != application.name:
        changes["name"] = {"from": application.name, "to": payload.name}
        application.name = payload.name
    if new_owner is not None and new_owner.id != application.owner_id:
        old_owner = await session.get(User, application.owner_id)
        assert old_owner is not None  # noqa: S101 - FK RESTRICT 保證存在
        changes["owner"] = {
            "from": {"id": str(old_owner.id), "employee_no": old_owner.employee_no},
            "to": {"id": str(new_owner.id), "employee_no": new_owner.employee_no},
        }
        application.owner_id = new_owner.id
    if changes:
        await session.commit()
        await session.refresh(application)  # updated_at 由資料庫更新，commit 後要重讀
        await audit.record(
            "application.updated", "application", application.id, {"changes": changes}
        )
    return SuccessResponse(data=await serialize_application(session, access))


@router.get(
    "/app-versions/{version_id}",
    response_model=SuccessResponse[AppVersionDetailData],
    responses=_errors(401, 403, 404),
)
async def get_app_version(
    version_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[AppVersionDetailData]:
    """單一版本（含 DSL 原文）；版本不存在或所屬應用看不到都回 404。"""
    version = await session.get(AppVersion, version_id)
    if version is None:
        # 先確認權限碼（403 優先），再回 404
        await application_visibility(session, current)
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個版本")
    try:
        await visible_application(session, current, application_id=version.application_id)
    except AppError as exc:
        if exc.status_code == 404:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個版本") from None
        raise
    [summary] = await serialize_versions(session, [version])
    return SuccessResponse(
        data=AppVersionDetailData(
            **summary.model_dump(), application_id=version.application_id, dsl=version.dsl
        )
    )


@router.get(
    "/applications/{application_id}/role-assignments",
    response_model=SuccessResponse[AppRoleAssignmentsData],
    responses=_errors(401, 403, 404),
)
async def list_role_assignments(
    application_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[AppRoleAssignmentsData]:
    """應用角色與指派。角色取自測試版本（沒有就用最新的有效版本）的 DSL；

    部門與平台角色選項只有能管理的人才有內容。
    """
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await get_role_assignments(session, access))


@router.put(
    "/applications/{application_id}/role-assignments",
    response_model=SuccessResponse[AppRoleAssignmentsData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def replace_role_assignments_endpoint(
    application_id: uuid.UUID,
    payload: AppRoleAssignmentsReplace,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[AppRoleAssignmentsData]:
    """整組取代應用角色指派（Project owner 或 `applications.manage`）。

    沒有版本、角色未在 DSL 宣告、對象不存在或停用、重複等錯誤會一次回 422，
    `details` 的 `path` 指出第幾筆的哪個欄位。
    """
    access = await visible_application(session, current, application_id=application_id)
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, _ROLES_MANAGE_DENIED)
    ensure_not_archived(access)
    return SuccessResponse(data=await replace_role_assignments(session, audit, access, payload))


@router.get(
    "/applications/{application_id}/versions",
    response_model=SuccessResponse[list[AppVersionData]],
    responses=_errors(401, 403, 404),
)
async def list_versions(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
) -> SuccessResponse[list[AppVersionData]]:
    """版本列表（新到舊）；不含 DSL 原文。"""
    access = await visible_application(session, current, application_id=application_id)
    base = select(AppVersion).where(AppVersion.application_id == access.application.id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.scalars(
        base.order_by(AppVersion.version.desc()).limit(page_size).offset((page - 1) * page_size)
    )
    items = await serialize_versions(session, rows.all())
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get(
    "/applications/{application_id}/deployments",
    response_model=SuccessResponse[list[DeploymentData]],
    responses=_errors(401, 403, 404),
)
async def list_deployments(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
    environment: Annotated[
        DeploymentEnvironment | None, Query(description="只列這個環境的部署（P5-e2 #77）")
    ] = None,
) -> SuccessResponse[list[DeploymentData]]:
    """部署紀錄（新到舊）；環境狀態由這裡推導（不另建 app_environments）。"""
    access = await visible_application(session, current, application_id=application_id)
    conditions = [Deployment.application_id == access.application.id]
    if environment is not None:
        conditions.append(Deployment.environment == environment)
    base = select(Deployment).where(*conditions)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.execute(
        select(Deployment, AppVersion.version)
        .join(AppVersion, AppVersion.id == Deployment.app_version_id)
        .where(*conditions)
        .order_by(Deployment.created_at.desc(), Deployment.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = await serialize_deployments(session, [(d, v) for d, v in rows.all()])
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.post(
    "/applications/{application_id}/repo/provision",
    response_model=SuccessResponse[ApplicationData],
    responses=_errors(401, 403, 404, 409, 503),
)
async def provision_repo(
    application_id: uuid.UUID,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ApplicationData]:
    """重新建立應用 repo（Gitea 不可用而失敗時用）。已建立好的直接回 200，不重複建立。

    Project owner 或 `applications.manage`；建立失敗回 503
    （原因寫在 message 與應用的 `repo.last_error`）。
    """
    access = await visible_application(session, current, application_id=application_id)
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, "只有專案 owner 或應用管理者可以重建應用 repo")
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能建立應用 repo")
    state = request.app.state
    result = await provision_with_audit(
        session,
        audit,
        access.application.id,
        git=state.git_client,
        cipher=state.secret_cipher,
        settings=state.gitea_settings,
    )
    if not result.ok:
        code = (
            ErrorCode.GIT_NOT_CONFIGURED
            if result.error_code == NOT_CONFIGURED_CODE
            else ErrorCode.GIT_PROVISION_FAILED
        )
        raise AppError(503, code, result.error_message or "應用 repo 建立失敗，請稍後重試")
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await serialize_application(session, access))


def _enqueue_deployment(request: Request, deployment_id: uuid.UUID) -> None:
    """交給 worker（預設 `agents` 佇列）；測試可用 `app.state.enqueue_deployment` 換掉。"""
    enqueue = getattr(request.app.state, "enqueue_deployment", None)
    if enqueue is None:
        from jb_one_worker.deploy_tasks import enqueue_deployment

        enqueue = enqueue_deployment
    enqueue(deployment_id)


@router.post(
    "/applications/{application_id}/deployments",
    status_code=202,
    response_model=SuccessResponse[DeploymentData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def create_application_deployment(
    application_id: uuid.UUID,
    payload: DeploymentCreate,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
) -> SuccessResponse[DeploymentData]:
    """把版本部署到測試環境（Project owner 或 `applications.manage`）。

    只建立 `queued` 的部署並交給 worker，回 202；用 `GET /deployments/{id}` 輪詢結果。
    目標版本號小於目前測試版本時是「切回舊版」（`rollback_from`＝目前測試版本）。
    已退回的版本 409、這個應用已有部署進行中 409 `DEPLOYMENT_IN_PROGRESS`、
    版本不屬於這個應用 422。
    """
    access = await visible_application(session, current, application_id=application_id)
    superseded: list[Any] = []
    deployment = await create_deployment(session, current, access, payload, events_out=superseded)
    await publish_events(request.app.state.redis.client, superseded)
    try:
        _enqueue_deployment(request, deployment.id)
    except Exception:
        logger.exception("deployment_enqueue_failed", deployment_id=str(deployment.id))
        await mark_queue_unavailable(session, deployment)
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, QUEUE_UNAVAILABLE_MESSAGE) from None
    # eager 模式（測試）下部署已在別的 session 跑完：重新讀這一列
    await session.refresh(deployment)
    return SuccessResponse(data=await deployment_data(session, deployment))


def _aware(value: datetime | None) -> datetime | None:
    """沒帶時區的時間當成台灣時間；其餘轉成 UTC。"""
    if value is None:
        return None
    return (value.replace(tzinfo=TAIPEI) if value.tzinfo is None else value).astimezone(UTC)


@router.get(
    "/deployments",
    response_model=SuccessResponse[list[DeploymentListItem]],
    responses=_errors(401, 403, 422),
)
async def list_all_deployments(
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
    application_id: uuid.UUID | None = None,
    environment: DeploymentEnvironment | None = None,
    status: DeploymentStatus | None = None,
    triggered_by: DeploymentTrigger | None = None,
    from_: Annotated[
        datetime | None,
        Query(alias="from", description="建立時間起（含）；沒帶時區視為台灣時間"),
    ] = None,
    to: Annotated[
        datetime | None, Query(description="建立時間迄（不含）；沒帶時區視為台灣時間")
    ] = None,
) -> SuccessResponse[list[DeploymentListItem]]:
    """部署管理中心（P5-f #78）：跨應用的部署列表（新到舊），只含看得到的應用。

    `applications.read`（IT Admin、System Admin、Auditor）看全部，其他人依應用可見性（ADR-0010）；
    兩個權限碼都沒有回 403。不回 `plan`、`log`，要看全文用 `GET /deployments/{id}`。
    """
    created_from, created_to = _aware(from_), _aware(to)
    if created_from is not None and created_to is not None and created_from >= created_to:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "from 必須早於 to",
            details=[{"field": "from", "message": "from 必須早於 to"}],
        )
    items, total = await list_visible_deployments(
        session,
        current,
        application_id=application_id,
        environment=environment,
        status=status,
        triggered_by=triggered_by,
        created_from=created_from,
        created_to=created_to,
        page=page,
        page_size=page_size,
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get(
    "/deployments/{deployment_id}",
    response_model=SuccessResponse[DeploymentDetailData],
    responses=_errors(401, 403, 404),
)
async def get_deployment(
    deployment_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[DeploymentDetailData]:
    """單一部署（含計畫 `plan` 與日誌 `log`）；不存在或所屬應用看不到都回 404。"""
    return SuccessResponse(data=await get_visible_deployment(session, current, deployment_id))


@router.post(
    "/applications/{application_id}/test-data/reset",
    response_model=SuccessResponse[TestDataResetData],
    responses=_errors(401, 403, 404, 409, 422, 503),
)
async def reset_application_test_data(
    application_id: uuid.UUID,
    payload: TestDataResetRequest,
    request: Request,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[TestDataResetData]:
    """清空測試環境的資料，保留資料表結構（Project owner 或 `applications.manage`）。

    要在 body 輸入應用代碼（`confirm_code`）確認。沒有測試版本 409 `APP_NOT_DEPLOYED`、
    有部署進行中 409 `DEPLOYMENT_IN_PROGRESS`、未設定內部密鑰 503 `RUNTIME_NOT_CONFIGURED`、
    runtime 失敗或逾時 503 `RUNTIME_UNAVAILABLE`。成功與失敗都寫稽核 `application.test_data_reset`。
    """
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await reset_test_data(request, session, audit, access, payload))
