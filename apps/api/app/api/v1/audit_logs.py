"""`/api/v1/audit-logs`：稽核紀錄查詢（唯讀）。

權限碼 `audit_logs.read`。範圍與遮蔽規則見 `app/services/audit_query.py`。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.core.errors import AppError
from app.schemas.audit import AuditLogItem
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.services.audit_query import SORT_COLUMNS, AuditQuery, AuditQueryService
from app.services.scope import resolve_department_scope

router = APIRouter(prefix="/audit-logs", tags=["audit-logs"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
ReadAudit = Annotated[CurrentUser, Depends(require_permissions("audit_logs.read"))]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def _service(session: SessionDep, current: ReadAudit) -> AuditQueryService:
    return AuditQueryService(session, await resolve_department_scope(session, current))


Service = Annotated[AuditQueryService, Depends(_service)]


@router.get(
    "", response_model=SuccessResponse[list[AuditLogItem]], responses=_errors(401, 403, 422)
)
async def list_audit_logs(
    service: Service,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    sort: Annotated[str, Query(description="欄位名稱，前面加 - 為由大到小")] = "-created_at",
    created_from: Annotated[
        datetime | None, Query(alias="from", description="起（含），ISO 8601")
    ] = None,
    created_to: Annotated[
        datetime | None, Query(alias="to", description="迄（含），ISO 8601")
    ] = None,
    user_id: uuid.UUID | None = None,
    action: Annotated[
        str | None, Query(max_length=100, description="前綴比對，例如 `auth.`")
    ] = None,
    resource_type: Annotated[str | None, Query(max_length=100)] = None,
    request_id: Annotated[str | None, Query(max_length=128)] = None,
) -> SuccessResponse[list[AuditLogItem]]:
    descending = sort.startswith("-")
    key = sort.lstrip("-")
    if key not in SORT_COLUMNS:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "不支援的排序欄位",
            details=[{"field": "sort", "allowed": sorted(SORT_COLUMNS)}],
        )
    if created_from and created_to and _naive_utc(created_from) > _naive_utc(created_to):
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "起始時間不能晚於結束時間",
            details=[{"field": "from"}],
        )
    items, total = await service.list_logs(
        AuditQuery(
            page=page,
            page_size=page_size,
            sort=key,
            descending=descending,
            created_from=created_from,
            created_to=created_to,
            user_id=user_id,
            action_prefix=action,
            resource_type=resource_type,
            request_id=request_id,
        )
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get("/actions", response_model=SuccessResponse[list[str]], responses=_errors(401, 403))
async def list_audit_actions(service: Service) -> SuccessResponse[list[str]]:
    """目前出現過的 action 清單（給前端下拉）。"""
    return SuccessResponse(data=await service.list_actions())


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)
