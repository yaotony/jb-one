"""`/api/v1`：Application、版本、部署、應用 repo（P4-a #47）。

可見性見 `services/applications.py`：看不到回 404，兩個權限碼（projects.read、applications.read）
都沒有回 403。Agent token 不出現在任何回應。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.core.errors import AppError
from app.models import AppVersion, Deployment
from app.schemas.application import ApplicationData, AppVersionData, DeploymentData
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services.applications import (
    NOT_CONFIGURED_CODE,
    provision_with_audit,
    serialize_application,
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


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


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
