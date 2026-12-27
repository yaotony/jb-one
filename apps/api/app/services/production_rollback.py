"""正式環境手動回復的預覽（P5-e2 #77；ADR-0020）。

`GET /applications/{id}/environments/production/rollback-preview?to=`：權限與檢查和回復本身相同
（`jb_one_worker.production.create_production_rollback`），再以 runtime 的
`environment=production` dry-run 預覽（會保留哪些欄位、是否被擋下）與程式碼服務的 digest 差異。
回復只切版本指標與 image、不還原資料（ADR-0020），所以預覽不列資料。
"""

from __future__ import annotations

import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.models import AppVersion, Deployment
from app.schemas.common import ErrorCode
from app.schemas.release import (
    ReleaseVersionRef,
    RollbackPreviewData,
    SchemaCheckData,
    ServiceChangeData,
)
from app.services.applications import ApplicationAccess
from app.services.release_gates import dry_run_summary, production_dry_run, service_changes

_DENIED = "只有專案 owner 或應用管理者可以回復正式環境"


async def rollback_target(
    session: AsyncSession, access: ApplicationAccess, target_version_id: uuid.UUID
) -> tuple[AppVersion, AppVersion]:
    """（目前的正式版本, 回復目標）；不符合時丟 AppError（403／409／422）。"""
    if not access.can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, _DENIED)
    application = access.application
    if application.current_version_id is None:
        raise AppError(409, ErrorCode.APP_NOT_DEPLOYED, "這個應用還沒有發布到正式環境")
    target = await session.get(AppVersion, target_version_id)
    if target is None or target.application_id != application.id:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "找不到這個版本，或它不屬於這個應用",
            details=[{"field": "to", "message": "找不到這個版本，或它不屬於這個應用"}],
        )
    if target.id == application.current_version_id:
        raise AppError(409, ErrorCode.CONFLICT, "這個版本已經是正式環境目前的版本")
    succeeded_before = await session.scalar(
        select(Deployment.id)
        .where(
            Deployment.application_id == application.id,
            Deployment.app_version_id == target.id,
            Deployment.environment == "production",
            Deployment.status == "succeeded",
        )
        .limit(1)
    )
    if succeeded_before is None:
        raise AppError(
            409,
            ErrorCode.CONFLICT,
            f"v{target.version} 從來沒有在正式環境部署成功過，不能回復到它",
        )
    current = await session.get(AppVersion, application.current_version_id)
    assert current is not None  # noqa: S101 - FK SET NULL，非 None 就存在
    return current, target


async def rollback_preview(
    session: AsyncSession,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    access: ApplicationAccess,
    target_version_id: uuid.UUID,
    *,
    request_id: str | None = None,
) -> RollbackPreviewData:
    current, target = await rollback_target(session, access, target_version_id)
    result = await production_dry_run(
        settings, transport, access.application.id, target.id, request_id=request_id
    )
    return RollbackPreviewData(
        application_id=access.application.id,
        from_version=ReleaseVersionRef(id=current.id, version=current.version),
        to_version=ReleaseVersionRef(id=target.id, version=target.version),
        schema_check=SchemaCheckData(**dry_run_summary(result)),
        blocked=result.status == "rejected",
        services=[
            ServiceChangeData(
                name=c.name,
                status=c.status,
                from_image_digest=c.from_image_digest,
                to_image_digest=c.to_image_digest,
            )
            for c in service_changes(current.services, target.services)
        ],
    )
