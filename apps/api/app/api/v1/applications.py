"""`/api/v1`：Application、版本、部署、應用 repo（P4-a #47）、應用程式中心與應用角色指派（#81）。

可見性見 `services/applications.py`：看不到回 404，兩個權限碼（projects.read、applications.read）
都沒有回 403。Agent token 不出現在任何回應。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.errors import AppError
from app.models import Application, AppVersion, Deployment, Project, User
from app.schemas.application import (
    ApplicationData,
    ApplicationUpdate,
    AppRoleAssignmentsData,
    AppRoleAssignmentsReplace,
    AppVersionData,
    AppVersionDetailData,
    DeploymentData,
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
    assigned_application_ids,
    provision_with_audit,
    serialize_application,
    serialize_applications,
    serialize_deployments,
    serialize_versions,
    visible_application,
)
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.project_scope import ARCHIVED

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
    status: Literal["draft", "testing"] | None = None,
    mine: bool = False,
) -> SuccessResponse[list[ApplicationData]]:
    """應用程式中心列表（依 `updated_at` 新到舊）。

    只列目前使用者看得到的應用；`q` 比對名稱或代碼（不分大小寫）；
    `mine=true` 只列自己有應用角色指派的應用。
    """
    visibility = await application_visibility(session, current)
    stmt = select(Application, Project).join(Project, Project.id == Application.project_id)
    if visibility is not None:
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
    if mine:
        stmt = stmt.where(Application.id.in_(await assigned_application_ids(session, current)))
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
) -> SuccessResponse[list[DeploymentData]]:
    """部署紀錄（新到舊）；環境狀態由這裡推導（不另建 app_environments）。"""
    access = await visible_application(session, current, application_id=application_id)
    base = select(Deployment).where(Deployment.application_id == access.application.id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.execute(
        select(Deployment, AppVersion.version)
        .join(AppVersion, AppVersion.id == Deployment.app_version_id)
        .where(Deployment.application_id == access.application.id)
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
