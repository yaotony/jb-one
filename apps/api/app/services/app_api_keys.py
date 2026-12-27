"""應用對外 API 金鑰（P6-d2 #67）：建立、列表、撤銷、呼叫紀錄、可核發的權限碼與 OpenAPI 文件。

- **權限**：建立、列表、撤銷、呼叫紀錄、可核發權限碼＝Project owner 或 `applications.manage`
  （`ApplicationAccess.can_manage`），其他看得到應用的人 403；OpenAPI 文件＝看得到應用的人都可以。
  已封存的專案不能建立金鑰（撤銷仍可以）。
- **金鑰**：格式與雜湊見 `jb_one_runtime.api_keys.codes`。明文只在建立的回應出現一次；資料庫、稽核、
  日誌都只有前綴與雜湊。每個應用每個環境最多 `ACTIVE_KEYS_MAX` 把有效（未撤銷、未過期）金鑰。
- **權限碼**：以這個環境**目前版本**的 DSL 檢查（`permission_errors`）；環境還沒部署 409
  `APP_NOT_DEPLOYED`。之後 DSL 改版拿掉的組合由 runtime 在請求時自動排除。
- **稽核**：`api_key.created`、`api_key.revoked`（resource_type `app_api_key`；details 不含明文）。
- **呼叫紀錄**：runtime 寫入，這裡只查詢；`purge_expired_calls` 給 worker 的保留期限清除用。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.timezone import TAIPEI
from app.models import Application, AppVersion, User
from app.models.api_key import AppApiCall, AppApiKey
from app.schemas.api_keys import (
    ApiCallData,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyData,
    ApiKeyEnvironment,
    ApiKeyRef,
    ApiKeyStatus,
    ApiPermissionOption,
    ApiPermissionsData,
)
from app.schemas.common import ErrorCode
from app.schemas.project import UserRef
from app.services.applications import ApplicationAccess
from app.services.audit import AuditRecorder
from app.services.project_scope import ARCHIVED
from jb_one_dsl import ApplicationDsl, load_dsl
from jb_one_runtime.api_keys.codes import (
    available_permissions,
    generate_key,
    parse_permission,
    permission_errors,
)
from jb_one_runtime.openapi import build_openapi

ACTIVE_KEYS_MAX = 20
EXPIRES_MAX_DAYS = 730
PURGE_BATCH_SIZE = 5000
_MANAGE_DENIED = "只有專案 owner 或應用管理者可以管理 API 金鑰"
_ENVIRONMENT_LABELS: dict[str, str] = {"test": "測試環境", "production": "正式環境"}
StatusClass = Literal["2xx", "3xx", "4xx", "5xx"]


def require_manage(access: ApplicationAccess) -> None:
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, _MANAGE_DENIED)


def _version_id(application: Application, environment: ApiKeyEnvironment) -> uuid.UUID | None:
    return (
        application.current_version_id
        if environment == "production"
        else application.test_version_id
    )


async def environment_dsl(
    session: AsyncSession, application: Application, environment: ApiKeyEnvironment
) -> tuple[AppVersion, ApplicationDsl] | None:
    """這個環境目前的版本與 DSL；還沒部署回 None。"""
    version_id = _version_id(application, environment)
    if version_id is None:
        return None
    version = await session.get(AppVersion, version_id)
    if version is None:
        return None
    return version, load_dsl(version.dsl)


def _not_deployed(environment: ApiKeyEnvironment, status_code: int = 409) -> AppError:
    return AppError(
        status_code,
        ErrorCode.APP_NOT_DEPLOYED,
        f"這個應用還沒有部署到{_ENVIRONMENT_LABELS[environment]}",
    )


def key_status(key: AppApiKey, now: datetime | None = None) -> ApiKeyStatus:
    if key.revoked_at is not None:
        return "revoked"
    if key.expires_at is not None and key.expires_at <= (now or datetime.now(UTC)):
        return "expired"
    return "active"


async def _user_refs(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, UserRef]:
    if not ids:
        return {}
    rows = await session.scalars(select(User).where(User.id.in_(ids)))
    return {u.id: UserRef(id=u.id, employee_no=u.employee_no, username=u.username) for u in rows}


async def serialize_keys(session: AsyncSession, keys: Sequence[AppApiKey]) -> list[ApiKeyData]:
    ids = {i for k in keys for i in (k.created_by, k.revoked_by) if i is not None}
    users = await _user_refs(session, ids)
    now = datetime.now(UTC)
    return [
        ApiKeyData(
            id=k.id,
            application_id=k.application_id,
            environment=k.environment,
            name=k.name,
            key_prefix=k.key_prefix,
            permissions=list(k.permissions),
            rate_limit_per_minute=k.rate_limit_per_minute,
            expires_at=k.expires_at,
            status=key_status(k, now),
            created_at=k.created_at,
            created_by=users.get(k.created_by) if k.created_by else None,
            revoked_at=k.revoked_at,
            revoked_by=users.get(k.revoked_by) if k.revoked_by else None,
            last_used_at=k.last_used_at,
        )
        for k in keys
    ]


def _aware(value: datetime) -> datetime:
    """沒帶時區的時間當成台灣時間；其餘轉成 UTC。"""
    return (value.replace(tzinfo=TAIPEI) if value.tzinfo is None else value).astimezone(UTC)


def _validation_error(details: list[dict[str, Any]]) -> AppError:
    return AppError(422, ErrorCode.VALIDATION_ERROR, "資料驗證失敗", details=details)


async def permission_options(
    session: AsyncSession, access: ApplicationAccess, environment: ApiKeyEnvironment
) -> ApiPermissionsData:
    require_manage(access)
    found = await environment_dsl(session, access.application, environment)
    if found is None:
        return ApiPermissionsData(environment=environment, version=None, options=[])
    version, dsl = found
    names = {entity.code: entity.name for entity in dsl.entities}
    options: list[ApiPermissionOption] = []
    for code in available_permissions(dsl):
        parsed = parse_permission(code)
        if parsed is None:  # 保險：可核發的一定合格
            continue
        entity, action = parsed
        options.append(
            ApiPermissionOption(
                code=code,
                entity=entity,
                entity_name=names.get(entity, entity),
                action=action,
            )
        )
    return ApiPermissionsData(environment=environment, version=version.version, options=options)


async def create_key(
    session: AsyncSession,
    audit: AuditRecorder,
    current_user_id: uuid.UUID,
    access: ApplicationAccess,
    payload: ApiKeyCreate,
) -> ApiKeyCreated:
    require_manage(access)
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能建立 API 金鑰")
    application = access.application
    environment = payload.environment
    found = await environment_dsl(session, application, environment)
    if found is None:
        raise _not_deployed(environment)
    _, dsl = found

    details: list[dict[str, Any]] = [
        {"field": f"permissions[{index}]", "code": code, "message": message}
        for index, code, message in permission_errors(payload.permissions, dsl)
    ]
    now = datetime.now(UTC)
    expires_at = _aware(payload.expires_at) if payload.expires_at is not None else None
    if expires_at is not None and expires_at <= now:
        details.append({"field": "expires_at", "code": "in_past", "message": "到期時間必須在未來"})
    elif expires_at is not None and expires_at > now + timedelta(days=EXPIRES_MAX_DAYS):
        details.append(
            {
                "field": "expires_at",
                "code": "too_far",
                "message": f"到期時間最多 {EXPIRES_MAX_DAYS} 天內",
            }
        )
    if details:
        raise _validation_error(details)

    active = await session.scalar(
        select(func.count())
        .select_from(AppApiKey)
        .where(
            AppApiKey.application_id == application.id,
            AppApiKey.environment == environment,
            AppApiKey.revoked_at.is_(None),
            (AppApiKey.expires_at.is_(None)) | (AppApiKey.expires_at > now),
        )
    )
    if (active or 0) >= ACTIVE_KEYS_MAX:
        raise AppError(
            409,
            ErrorCode.CONFLICT,
            f"每個環境最多 {ACTIVE_KEYS_MAX} 把有效的 API 金鑰，請先撤銷不用的金鑰",
        )

    generated = generate_key(environment)
    key = AppApiKey(
        application_id=application.id,
        environment=environment,
        name=payload.name,
        key_prefix=generated.prefix,
        key_hash=generated.hash,
        permissions=list(payload.permissions),
        rate_limit_per_minute=payload.rate_limit_per_minute,
        expires_at=expires_at,
        created_by=current_user_id,
    )
    session.add(key)
    await session.commit()
    await session.refresh(key)
    await audit.record(
        "api_key.created",
        "app_api_key",
        key.id,
        {
            "application_id": str(application.id),
            "environment": environment,
            "name": key.name,
            "key_prefix": key.key_prefix,
            "permissions": list(key.permissions),
            "rate_limit_per_minute": key.rate_limit_per_minute,
            "expires_at": None if key.expires_at is None else key.expires_at.isoformat(),
        },
    )
    [data] = await serialize_keys(session, [key])
    return ApiKeyCreated(key=data, secret=generated.plaintext)


async def list_keys(
    session: AsyncSession, access: ApplicationAccess, environment: ApiKeyEnvironment | None
) -> list[ApiKeyData]:
    require_manage(access)
    stmt = select(AppApiKey).where(AppApiKey.application_id == access.application.id)
    if environment is not None:
        stmt = stmt.where(AppApiKey.environment == environment)
    rows = await session.scalars(stmt.order_by(AppApiKey.created_at.desc(), AppApiKey.id))
    return await serialize_keys(session, rows.all())


async def revoke_key(
    session: AsyncSession,
    audit: AuditRecorder,
    current_user_id: uuid.UUID,
    access: ApplicationAccess,
    key_id: uuid.UUID,
) -> ApiKeyData:
    require_manage(access)
    key = await session.scalar(
        select(AppApiKey)
        .where(AppApiKey.id == key_id, AppApiKey.application_id == access.application.id)
        .with_for_update()
    )
    if key is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這把 API 金鑰")
    if key.revoked_at is not None:
        raise AppError(409, ErrorCode.CONFLICT, "這把 API 金鑰已經撤銷")
    key.revoked_at = datetime.now(UTC)
    key.revoked_by = current_user_id
    await session.commit()
    await session.refresh(key)
    await audit.record(
        "api_key.revoked",
        "app_api_key",
        key.id,
        {
            "application_id": str(key.application_id),
            "environment": key.environment,
            "name": key.name,
            "key_prefix": key.key_prefix,
        },
    )
    [data] = await serialize_keys(session, [key])
    return data


@dataclass(frozen=True)
class CallFilters:
    environment: ApiKeyEnvironment | None = None
    key_id: uuid.UUID | None = None
    status: int | None = None
    status_class: StatusClass | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None


def _call_conditions(application_id: uuid.UUID, filters: CallFilters) -> list[Any]:
    conditions: list[Any] = [AppApiCall.application_id == application_id]
    if filters.environment is not None:
        conditions.append(AppApiCall.environment == filters.environment)
    if filters.key_id is not None:
        conditions.append(AppApiCall.key_id == filters.key_id)
    if filters.status is not None:
        conditions.append(AppApiCall.status == filters.status)
    if filters.status_class is not None:
        low = int(filters.status_class[0]) * 100
        conditions.append(AppApiCall.status.between(low, low + 99))
    if filters.occurred_from is not None:
        conditions.append(AppApiCall.occurred_at >= _aware(filters.occurred_from))
    if filters.occurred_to is not None:
        conditions.append(AppApiCall.occurred_at < _aware(filters.occurred_to))
    return conditions


async def list_calls(
    session: AsyncSession,
    access: ApplicationAccess,
    filters: CallFilters,
    *,
    page: int,
    page_size: int,
) -> tuple[list[ApiCallData], int]:
    require_manage(access)
    if (
        filters.occurred_from is not None
        and filters.occurred_to is not None
        and _aware(filters.occurred_from) >= _aware(filters.occurred_to)
    ):
        raise _validation_error(
            [{"field": "from", "code": "invalid_range", "message": "from 必須早於 to"}]
        )
    conditions = _call_conditions(access.application.id, filters)
    total = await session.scalar(select(func.count()).select_from(AppApiCall).where(*conditions))
    stmt = (
        select(AppApiCall, AppApiKey)
        .join(AppApiKey, AppApiKey.id == AppApiCall.key_id)
        .where(*conditions)
        .order_by(AppApiCall.occurred_at.desc(), AppApiCall.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = [
        ApiCallData(
            id=call.id,
            key=ApiKeyRef(id=key.id, name=key.name, key_prefix=key.key_prefix),
            environment=call.environment,
            occurred_at=call.occurred_at,
            method=call.method,
            path=call.path,
            status=call.status,
            duration_ms=call.duration_ms,
            source_ip=call.source_ip,
            request_id=call.request_id,
        )
        for call, key in (await session.execute(stmt)).all()
    ]
    return items, int(total or 0)


async def openapi_document(
    session: AsyncSession, access: ApplicationAccess, environment: ApiKeyEnvironment
) -> dict[str, Any]:
    application = access.application
    found = await environment_dsl(session, application, environment)
    if found is None:
        raise _not_deployed(environment, status_code=404)
    version, dsl = found
    return build_openapi(
        dsl,
        app_code=application.code,
        app_name=application.name,
        environment=environment,
        version=version.version,
    )


async def purge_expired_calls(
    session: AsyncSession, *, retention_days: int, batch_size: int = PURGE_BATCH_SIZE
) -> int:
    """刪除超過保留天數的呼叫紀錄（分批，每批一個交易）；回傳刪除筆數。"""
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    deleted = 0
    while True:
        ids = select(AppApiCall.id).where(AppApiCall.occurred_at < cutoff).limit(batch_size)
        result = await session.execute(delete(AppApiCall).where(AppApiCall.id.in_(ids)))
        await session.commit()
        count = int(getattr(result, "rowcount", 0) or 0)
        deleted += count
        if count < batch_size:
            return deleted
