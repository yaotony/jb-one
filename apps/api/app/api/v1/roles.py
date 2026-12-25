"""`/api/v1/roles` 與 `/api/v1/permissions`：角色與權限碼管理。

讀取 `roles.read`；寫入 `roles.manage`。內建角色唯讀。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.schemas.auth import MessageData
from app.schemas.common import ErrorResponse, SuccessResponse
from app.schemas.roles import (
    PermissionItem,
    RoleCreate,
    RoleItem,
    RolePermissionsUpdate,
    RoleUpdate,
)
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.role_admin import RoleAdminService

router = APIRouter(tags=["roles"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def get_read_service(
    session: SessionDep,
    audit: AuditDep,
    current: Annotated[CurrentUser, Depends(require_permissions("roles.read"))],
) -> RoleAdminService:
    return RoleAdminService(session, audit, current)


async def get_manage_service(
    session: SessionDep,
    audit: AuditDep,
    current: Annotated[CurrentUser, Depends(require_permissions("roles.manage"))],
) -> RoleAdminService:
    return RoleAdminService(session, audit, current)


ReadService = Annotated[RoleAdminService, Depends(get_read_service)]
ManageService = Annotated[RoleAdminService, Depends(get_manage_service)]


@router.get(
    "/permissions",
    response_model=SuccessResponse[list[PermissionItem]],
    responses=_errors(401, 403),
)
async def list_permissions(service: ReadService) -> SuccessResponse[list[PermissionItem]]:
    """所有權限碼與說明（角色權限頁的勾選清單）。"""
    return SuccessResponse(data=await service.list_permissions())


@router.get("/roles", response_model=SuccessResponse[list[RoleItem]], responses=_errors(401, 403))
async def list_roles(service: ReadService) -> SuccessResponse[list[RoleItem]]:
    return SuccessResponse(data=await service.list_roles())


@router.post(
    "/roles",
    status_code=201,
    response_model=SuccessResponse[RoleItem],
    responses=_errors(401, 403, 409, 422),
)
async def create_role(payload: RoleCreate, service: ManageService) -> SuccessResponse[RoleItem]:
    return SuccessResponse(data=await service.create_role(payload))


@router.patch(
    "/roles/{role_id}",
    response_model=SuccessResponse[RoleItem],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_role(
    role_id: uuid.UUID, payload: RoleUpdate, service: ManageService
) -> SuccessResponse[RoleItem]:
    return SuccessResponse(data=await service.update_role(role_id, payload))


@router.delete(
    "/roles/{role_id}",
    response_model=SuccessResponse[MessageData],
    responses=_errors(401, 403, 404, 409),
)
async def delete_role(role_id: uuid.UUID, service: ManageService) -> SuccessResponse[MessageData]:
    """內建角色、或還有使用者被指派的角色不能刪除（409）。"""
    await service.delete_role(role_id)
    return SuccessResponse(data=MessageData(message="角色已刪除"))


@router.post(
    "/roles/{role_id}/permissions",
    response_model=SuccessResponse[RoleItem],
    responses=_errors(401, 403, 404, 409, 422),
)
async def set_role_permissions(
    role_id: uuid.UUID, payload: RolePermissionsUpdate, service: ManageService
) -> SuccessResponse[RoleItem]:
    """以傳入的權限碼取代這個角色的全部權限。內建角色不可修改。"""
    return SuccessResponse(data=await service.set_permissions(role_id, payload.permission_codes))
