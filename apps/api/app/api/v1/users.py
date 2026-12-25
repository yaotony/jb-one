"""`/api/v1/users`：使用者列表、建立、明細、修改（含停用）、CSV 匯入、解除 SSO 綁定。

權限碼：讀取 `users.read`；寫入 `users.manage`。部門範圍與角色指派限制見
`app/services/user_admin.py`。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.core.errors import AppError
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.users import ImportResult, UserCreate, UserItem, UserStatus, UserUpdate
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.scope import resolve_department_scope
from app.services.user_admin import SORT_COLUMNS, ListParams, UserAdminService

router = APIRouter(prefix="/users", tags=["users"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("users.read"))]
ManageUser = Annotated[CurrentUser, Depends(require_permissions("users.manage"))]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def _service(session: SessionDep, audit: AuditDep, current: CurrentUser) -> UserAdminService:
    scope = await resolve_department_scope(session, current)
    return UserAdminService(session, audit, current, scope)


async def get_read_service(
    session: SessionDep, audit: AuditDep, current: ReadUser
) -> UserAdminService:
    return await _service(session, audit, current)


async def get_manage_service(
    session: SessionDep, audit: AuditDep, current: ManageUser
) -> UserAdminService:
    return await _service(session, audit, current)


ReadService = Annotated[UserAdminService, Depends(get_read_service)]
ManageService = Annotated[UserAdminService, Depends(get_manage_service)]


@router.get("", response_model=SuccessResponse[list[UserItem]], responses=_errors(401, 403, 422))
async def list_users(
    service: ReadService,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[str, Query(description="欄位名稱，前面加 - 為由大到小")] = "employee_no",
    q: Annotated[str | None, Query(max_length=100, description="姓名、員工編號、email")] = None,
    department_id: uuid.UUID | None = None,
    status: UserStatus | None = None,
) -> SuccessResponse[list[UserItem]]:
    descending = sort.startswith("-")
    key = sort.lstrip("-")
    if key not in SORT_COLUMNS:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "不支援的排序欄位",
            details=[{"field": "sort", "allowed": sorted(SORT_COLUMNS)}],
        )
    items, total = await service.list_users(
        ListParams(
            page=page,
            page_size=page_size,
            sort=key,
            descending=descending,
            q=q,
            department_id=department_id,
            status=status,
        )
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.post(
    "",
    status_code=201,
    response_model=SuccessResponse[UserItem],
    responses=_errors(401, 403, 409, 422),
)
async def create_user(payload: UserCreate, service: ManageService) -> SuccessResponse[UserItem]:
    return SuccessResponse(data=await service.create_user(payload))


@router.post(
    "/import",
    status_code=201,
    response_model=SuccessResponse[ImportResult],
    responses=_errors(401, 403, 409, 422),
)
async def import_users(request: Request, service: ManageService) -> SuccessResponse[ImportResult]:
    """CSV 批次匯入。請求本文直接是 CSV 文字（`Content-Type: text/csv`，UTF-8）。

    欄位：`employee_no,username,email,department_code,roles`（roles 用分號分隔，可留空）。
    整批成功或整批失敗；錯誤的 `details` 帶行號（標題列為第 1 行）。
    """
    created = await service.import_csv(await request.body())
    return SuccessResponse(data=ImportResult(created=created))


@router.get(
    "/{user_id}", response_model=SuccessResponse[UserItem], responses=_errors(401, 403, 404)
)
async def get_user(user_id: uuid.UUID, service: ReadService) -> SuccessResponse[UserItem]:
    return SuccessResponse(data=await service.get_user(user_id))


@router.patch(
    "/{user_id}",
    response_model=SuccessResponse[UserItem],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_user(
    user_id: uuid.UUID, payload: UserUpdate, service: ManageService
) -> SuccessResponse[UserItem]:
    return SuccessResponse(data=await service.update_user(user_id, payload))


@router.post(
    "/{user_id}/unbind-sso",
    response_model=SuccessResponse[UserItem],
    responses=_errors(401, 403, 404, 409),
)
async def unbind_sso(user_id: uuid.UUID, service: ManageService) -> SuccessResponse[UserItem]:
    """解除 SSO 綁定（ADR-0013），寫入稽核。下次 SSO 登入會重新用 email 綁定。"""
    return SuccessResponse(data=await service.unbind_sso(user_id))
