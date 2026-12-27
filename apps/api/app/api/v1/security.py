"""`/api/v1`：資安掃描閘門（P5-c #74）。

- 讀（不新增權限碼）：
  - `GET /builds/{id}/findings`、`GET /security/findings`、`GET /security/scans`：依應用可見性
    （Project 成員或 applications.read；看不到回 404，沿用 #51 的規則；兩個權限碼都沒有回 403）。
  - `GET /security/settings`：登入即可。
- 管理（`security.manage`）：`PUT /security/settings`、`GET／POST /security/exceptions`、
  `DELETE /security/exceptions/{id}`（撤銷，不實際刪除）。異動寫稽核。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, CurrentUserDep, require_permissions
from app.core.database import get_session
from app.schemas.common import ErrorResponse, SuccessResponse
from app.schemas.security import (
    SecurityExceptionCreate,
    SecurityExceptionData,
    SecurityFindingData,
    SecurityScanData,
    SecuritySettingsData,
    SecuritySettingsUpdate,
    SecuritySeverity,
    SecurityTool,
)
from app.services import security as service
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.code_services import visible_build

router = APIRouter(tags=["security"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
SecurityManager = Annotated[CurrentUser, Depends(require_permissions(service.MANAGE))]
PAGE_SIZE_MAX = 100


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


@router.get(
    "/builds/{build_id}/findings",
    response_model=SuccessResponse[list[SecurityFindingData]],
    responses=_errors(401, 403, 404),
)
async def get_build_findings(
    build_id: uuid.UUID, current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[list[SecurityFindingData]]:
    """一次建置的資安掃描 finding（含被例外蓋掉的，`exception_id` 非 null），嚴重度高到低。"""
    found = await visible_build(session, current, build_id)
    items = await service.build_findings(session, found)
    return SuccessResponse(data=items, meta={"total": len(items)})


@router.get(
    "/security/findings",
    response_model=SuccessResponse[list[SecurityFindingData]],
    responses=_errors(401, 403, 404),
)
async def list_findings(
    current: CurrentUserDep,
    session: SessionDep,
    application_id: uuid.UUID | None = None,
    severity: SecuritySeverity | None = None,
    tool: SecurityTool | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 50,
) -> SuccessResponse[list[SecurityFindingData]]:
    """看得到的應用的 finding（新到舊）；指定看不到的應用回 404。"""
    items, total = await service.list_findings(
        session,
        current,
        application_id=application_id,
        severity=severity,
        tool=tool,
        page=page,
        page_size=page_size,
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get(
    "/security/scans",
    response_model=SuccessResponse[list[SecurityScanData]],
    responses=_errors(401, 403),
)
async def list_recent_scans(
    current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[list[SecurityScanData]]:
    """每個看得到的程式碼服務最近一次結束的建置的掃描結果（設定 › 資安掃描 › 最近掃描）。"""
    items = await service.recent_scans(session, current)
    return SuccessResponse(data=items, meta={"total": len(items)})


@router.get(
    "/security/settings",
    response_model=SuccessResponse[SecuritySettingsData],
    responses=_errors(401),
)
async def get_settings(
    current: CurrentUserDep, session: SessionDep
) -> SuccessResponse[SecuritySettingsData]:
    return SuccessResponse(data=await service.get_settings(session, current))


@router.put(
    "/security/settings",
    response_model=SuccessResponse[SecuritySettingsData],
    responses=_errors(401, 403, 422),
)
async def update_settings(
    payload: SecuritySettingsUpdate, current: SecurityManager, session: SessionDep, audit: AuditDep
) -> SuccessResponse[SecuritySettingsData]:
    """調整門檻；有變更時寫稽核 `security.settings.updated`（含前後值）。"""
    data = await service.update_settings(session, audit, current, payload.severity_threshold)
    return SuccessResponse(data=data)


@router.get(
    "/security/exceptions",
    response_model=SuccessResponse[list[SecurityExceptionData]],
    responses=_errors(401, 403),
)
async def list_exceptions(
    current: SecurityManager, session: SessionDep, application_id: uuid.UUID | None = None
) -> SuccessResponse[list[SecurityExceptionData]]:
    """全部例外（新到舊，含已到期與已撤銷）。"""
    items = await service.list_exceptions(session, application_id)
    return SuccessResponse(data=items, meta={"total": len(items)})


@router.post(
    "/security/exceptions",
    status_code=201,
    response_model=SuccessResponse[SecurityExceptionData],
    responses=_errors(401, 403, 404, 422),
)
async def create_exception(
    payload: SecurityExceptionCreate,
    current: SecurityManager,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[SecurityExceptionData]:
    """新增例外：理由與到期日必填，到期日最晚為現在起 90 天；寫稽核 security.exception.created。"""
    data = await service.create_exception(session, audit, current, payload)
    return SuccessResponse(data=data)


@router.delete(
    "/security/exceptions/{exception_id}",
    response_model=SuccessResponse[SecurityExceptionData],
    responses=_errors(401, 403, 404, 409),
)
async def revoke_exception(
    exception_id: uuid.UUID, current: SecurityManager, session: SessionDep, audit: AuditDep
) -> SuccessResponse[SecurityExceptionData]:
    """撤銷例外（不實際刪除）；下一次建置起不再生效。寫稽核 `security.exception.revoked`。"""
    data = await service.revoke_exception(session, audit, current, exception_id)
    return SuccessResponse(data=data)
