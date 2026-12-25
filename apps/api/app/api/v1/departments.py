"""`/api/v1/departments`：部門階層列表、建立、修改。

讀取 `departments.read`；寫入 `departments.manage`。範圍規則見 `app/services/scope.py`。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.schemas.common import ErrorResponse, SuccessResponse
from app.schemas.departments import DepartmentCreate, DepartmentItem, DepartmentUpdate
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.department_admin import DepartmentAdminService
from app.services.scope import resolve_department_scope

router = APIRouter(prefix="/departments", tags=["departments"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def get_read_service(
    session: SessionDep,
    audit: AuditDep,
    current: Annotated[CurrentUser, Depends(require_permissions("departments.read"))],
) -> DepartmentAdminService:
    return DepartmentAdminService(session, audit, await resolve_department_scope(session, current))


async def get_manage_service(
    session: SessionDep,
    audit: AuditDep,
    current: Annotated[CurrentUser, Depends(require_permissions("departments.manage"))],
) -> DepartmentAdminService:
    return DepartmentAdminService(session, audit, await resolve_department_scope(session, current))


ReadService = Annotated[DepartmentAdminService, Depends(get_read_service)]
ManageService = Annotated[DepartmentAdminService, Depends(get_manage_service)]


@router.get("", response_model=SuccessResponse[list[DepartmentItem]], responses=_errors(401, 403))
async def list_departments(service: ReadService) -> SuccessResponse[list[DepartmentItem]]:
    """依階層（深度優先）排序的部門清單；`depth` 供前端縮排。"""
    return SuccessResponse(data=await service.list_departments())


@router.post(
    "",
    status_code=201,
    response_model=SuccessResponse[DepartmentItem],
    responses=_errors(401, 403, 409, 422),
)
async def create_department(
    payload: DepartmentCreate, service: ManageService
) -> SuccessResponse[DepartmentItem]:
    return SuccessResponse(data=await service.create_department(payload))


@router.patch(
    "/{department_id}",
    response_model=SuccessResponse[DepartmentItem],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_department(
    department_id: uuid.UUID, payload: DepartmentUpdate, service: ManageService
) -> SuccessResponse[DepartmentItem]:
    return SuccessResponse(data=await service.update_department(department_id, payload))
