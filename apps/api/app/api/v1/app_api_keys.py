"""`/api/v1/applications/{id}/api-keys`、`/api-calls`、`/api-permissions`、`/openapi.json`：
應用對外 API 金鑰、呼叫紀錄、可核發權限碼與 OpenAPI 文件（P6-d2 #67）。

權限與規則見 `services/app_api_keys.py`。金鑰本身由 runtime 的資料 API 驗證
（`jb_one_runtime.api_keys`）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.database import get_session
from app.schemas.api_keys import (
    ApiCallData,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyData,
    ApiKeyEnvironment,
    ApiPermissionsData,
)
from app.schemas.common import ErrorResponse, SuccessResponse
from app.services import app_api_keys as service
from app.services.applications import visible_application
from app.services.audit import AuditRecorder, get_audit_recorder

router = APIRouter(tags=["api-keys"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
PAGE_SIZE_MAX = 100


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


@router.get(
    "/applications/{application_id}/api-keys",
    response_model=SuccessResponse[list[ApiKeyData]],
    responses=_errors(401, 403, 404, 422),
)
async def list_api_keys(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    environment: ApiKeyEnvironment | None = None,
) -> SuccessResponse[list[ApiKeyData]]:
    """金鑰列表（新到舊，含已撤銷與已過期；沒有明文與雜湊）。

    Project owner 或 `applications.manage`。
    """
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await service.list_keys(session, access, environment))


@router.post(
    "/applications/{application_id}/api-keys",
    status_code=201,
    response_model=SuccessResponse[ApiKeyCreated],
    responses=_errors(401, 403, 404, 409, 422),
)
async def create_api_key(
    application_id: uuid.UUID,
    payload: ApiKeyCreate,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ApiKeyCreated]:
    """建立金鑰；回應的 `secret` 是明文，**只出現這一次**。

    環境還沒部署 409 `APP_NOT_DEPLOYED`；權限碼不合格、到期時間不合理 422（`details` 逐項列出）；
    有效金鑰已達上限或專案已封存 409。稽核 `api_key.created`。
    """
    access = await visible_application(session, current, application_id=application_id)
    created = await service.create_key(session, audit, current.user.id, access, payload)
    return SuccessResponse(data=created)


@router.post(
    "/applications/{application_id}/api-keys/{key_id}/revoke",
    response_model=SuccessResponse[ApiKeyData],
    responses=_errors(401, 403, 404, 409),
)
async def revoke_api_key(
    application_id: uuid.UUID,
    key_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ApiKeyData]:
    """撤銷（軟刪除）；runtime 下一個請求就回 401。已撤銷 409。稽核 `api_key.revoked`。"""
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(
        data=await service.revoke_key(session, audit, current.user.id, access, key_id)
    )


@router.get(
    "/applications/{application_id}/api-calls",
    response_model=SuccessResponse[list[ApiCallData]],
    responses=_errors(401, 403, 404, 422),
)
async def list_api_calls(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 20,
    environment: ApiKeyEnvironment | None = None,
    key_id: uuid.UUID | None = None,
    status: Annotated[int | None, Query(ge=100, le=599)] = None,
    status_class: service.StatusClass | None = None,
    from_: Annotated[
        datetime | None, Query(alias="from", description="時間起（含）；沒帶時區視為台灣時間")
    ] = None,
    to: Annotated[
        datetime | None, Query(description="時間迄（不含）；沒帶時區視為台灣時間")
    ] = None,
) -> SuccessResponse[list[ApiCallData]]:
    """呼叫紀錄（新到舊）。Project owner 或 `applications.manage`。"""
    access = await visible_application(session, current, application_id=application_id)
    filters = service.CallFilters(
        environment=environment,
        key_id=key_id,
        status=status,
        status_class=status_class,
        occurred_from=from_,
        occurred_to=to,
    )
    items, total = await service.list_calls(
        session, access, filters, page=page, page_size=page_size
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.get(
    "/applications/{application_id}/api-permissions",
    response_model=SuccessResponse[ApiPermissionsData],
    responses=_errors(401, 403, 404, 422),
)
async def list_api_permissions(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    environment: ApiKeyEnvironment = "test",
) -> SuccessResponse[ApiPermissionsData]:
    """這個環境目前版本可核發的權限碼（建立金鑰的選項）；還沒部署時 `options` 是空的。"""
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await service.permission_options(session, access, environment))


@router.get(
    "/applications/{application_id}/openapi.json",
    response_model=SuccessResponse[dict[str, Any]],
    responses=_errors(401, 403, 404, 422),
)
async def get_openapi_document(
    application_id: uuid.UUID,
    current: CurrentUserDep,
    session: SessionDep,
    environment: ApiKeyEnvironment = "test",
) -> SuccessResponse[dict[str, Any]]:
    """由這個環境目前版本的 DSL 產生的 OpenAPI 3.1 文件（`data`）；看得到應用的人都能取得。

    和其他端點一樣包在 `{success, data}` 裡（這個端點要平台登入，工具無法直接匯入網址）；
    前端「API」分頁可以下載 `data` 成 openapi.json。環境還沒部署 404 `APP_NOT_DEPLOYED`。
    """
    access = await visible_application(session, current, application_id=application_id)
    return SuccessResponse(data=await service.openapi_document(session, access, environment))
