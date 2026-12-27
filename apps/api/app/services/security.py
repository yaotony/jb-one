"""資安掃描閘門的查詢與管理（P5-c #74）：findings、最近掃描、門檻、例外。

- 讀取不新增權限碼：findings 與最近掃描依應用可見性過濾（看不到應用回 404，沿用 #51 的規則），
  門檻登入即可讀。
- 門檻與例外的異動需要 `security.manage`，每次異動寫稽核：
  `security.settings.updated`、`security.exception.created`、`security.exception.revoked`
  （誰、何時由稽核本身記錄；details 帶應用、工具、規則、套件、理由、到期日）。
- 例外到期日必須在未來、最晚為現在起 90 天（資料庫也有 CHECK）；撤銷只寫 `revoked_at`，不刪除。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.models import (
    Application,
    CodeService,
    CodeServiceBuild,
    SecurityException,
    SecurityFinding,
    SecuritySetting,
    User,
)
from app.models.code_service import TERMINAL_BUILD_STATUSES
from app.models.security import DEFAULT_SEVERITY_THRESHOLD, EXCEPTION_MAX_DAYS
from app.schemas.code_service import BuildCheckData
from app.schemas.common import ErrorCode
from app.schemas.project import UserRef
from app.schemas.security import (
    SecurityExceptionCreate,
    SecurityExceptionData,
    SecurityFindingData,
    SecurityScanData,
    SecuritySettingsData,
)
from app.services.applications import application_visibility, visible_application
from app.services.audit import AuditRecorder
from app.services.code_services import BuildAccess
from app.services.security_gate import SEVERITY_RANK, exception_status
from jb_one_sandbox import SECURITY_CHECKS, SEVERITIES

MANAGE = "security.manage"
SETTINGS_UPDATED = "security.settings.updated"
EXCEPTION_CREATED = "security.exception.created"
EXCEPTION_REVOKED = "security.exception.revoked"
_EXCEPTION_NOT_FOUND = "找不到這筆例外"


async def _users(session: AsyncSession, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, UserRef]:
    wanted = {value for value in ids if value is not None}
    if not wanted:
        return {}
    rows = await session.scalars(select(User).where(User.id.in_(wanted)))
    return {
        row.id: UserRef(id=row.id, employee_no=row.employee_no, username=row.username)
        for row in rows
    }


# ---- findings ----


def _finding(row: SecurityFinding, service: CodeService) -> SecurityFindingData:
    return SecurityFindingData(
        id=row.id,
        build_id=row.build_id,
        application_id=service.application_id,
        service_id=service.id,
        service_name=service.name,
        tool=row.tool,
        rule_id=row.rule_id,
        severity=row.severity,
        file=row.file,
        line=row.line,
        package=row.package,
        installed_version=row.installed_version,
        fixed_version=row.fixed_version,
        message=row.message,
        fingerprint=row.fingerprint,
        exception_id=row.exception_id,
        created_at=row.created_at,
    )


async def build_findings(session: AsyncSession, found: BuildAccess) -> list[SecurityFindingData]:
    """一次建置的全部 finding（含被例外蓋掉的），嚴重度高到低。"""
    rows = (
        await session.scalars(
            select(SecurityFinding).where(SecurityFinding.build_id == found.build.id)
        )
    ).all()
    ordered = sorted(
        rows,
        key=lambda r: (-SEVERITY_RANK.get(r.severity, 0), r.tool, r.file or "", r.line or 0),
    )
    return [_finding(row, found.service) for row in ordered]


async def list_findings(
    session: AsyncSession,
    current: CurrentUser,
    *,
    application_id: uuid.UUID | None,
    severity: str | None,
    tool: str | None,
    page: int,
    page_size: int,
) -> tuple[list[SecurityFindingData], int]:
    visibility = await application_visibility(session, current)
    if application_id is not None:
        await visible_application(session, current, application_id=application_id)  # 看不到 404
    stmt = (
        select(SecurityFinding, CodeService)
        .join(CodeServiceBuild, CodeServiceBuild.id == SecurityFinding.build_id)
        .join(CodeService, CodeService.id == CodeServiceBuild.service_id)
        .join(Application, Application.id == CodeService.application_id)
    )
    if visibility is not None:
        stmt = stmt.where(visibility)
    if application_id is not None:
        stmt = stmt.where(Application.id == application_id)
    if severity is not None:
        stmt = stmt.where(SecurityFinding.severity == severity)
    if tool is not None:
        stmt = stmt.where(SecurityFinding.tool == tool)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(
        stmt.order_by(SecurityFinding.created_at.desc(), SecurityFinding.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    return [_finding(finding, service) for finding, service in rows.all()], int(total)


# ---- 最近掃描 ----


def _scan_status(checks: Sequence[dict[str, Any]]) -> str:
    if not checks:
        return "not_run"
    statuses = {str(check.get("status")) for check in checks}
    if "error" in statuses:
        return "error"
    if "failed" in statuses:
        return "failed"
    return "passed"


async def recent_scans(session: AsyncSession, current: CurrentUser) -> list[SecurityScanData]:
    """每個（看得到的、未封存的）程式碼服務最近一次結束的建置的掃描結果。"""
    visibility = await application_visibility(session, current)
    latest = (
        select(CodeServiceBuild.id)
        .where(CodeServiceBuild.status.in_(sorted(TERMINAL_BUILD_STATUSES)))
        .order_by(CodeServiceBuild.service_id, CodeServiceBuild.created_at.desc())
        .ext(distinct_on(CodeServiceBuild.service_id))
    )
    stmt = (
        select(CodeServiceBuild, CodeService, Application)
        .join(CodeService, CodeService.id == CodeServiceBuild.service_id)
        .join(Application, Application.id == CodeService.application_id)
        .where(CodeServiceBuild.id.in_(latest), CodeService.status == "active")
        .order_by(Application.name, CodeService.name)
    )
    if visibility is not None:
        stmt = stmt.where(visibility)
    rows = (await session.execute(stmt)).all()
    build_ids = [build.id for build, _, _ in rows]
    counts: dict[uuid.UUID, dict[str, int]] = {}
    excepted: dict[uuid.UUID, int] = {}
    if build_ids:
        grouped = await session.execute(
            select(
                SecurityFinding.build_id,
                SecurityFinding.severity,
                SecurityFinding.exception_id.is_not(None),
                func.count(),
            )
            .where(SecurityFinding.build_id.in_(build_ids))
            .group_by(
                SecurityFinding.build_id,
                SecurityFinding.severity,
                SecurityFinding.exception_id.is_not(None),
            )
        )
        for build_id, severity, is_excepted, count in grouped.all():
            if is_excepted:
                excepted[build_id] = excepted.get(build_id, 0) + int(count)
            else:
                bucket = counts.setdefault(build_id, dict.fromkeys(SEVERITIES, 0))
                bucket[str(severity)] = bucket.get(str(severity), 0) + int(count)
    items: list[SecurityScanData] = []
    for build, service, application in rows:
        checks = [c for c in build.checks if c.get("name") in SECURITY_CHECKS]
        items.append(
            SecurityScanData(
                application_id=application.id,
                application_code=application.code,
                application_name=application.name,
                project_id=application.project_id,
                service_id=service.id,
                service_name=service.name,
                build_id=build.id,
                trigger=build.trigger,
                build_status=build.status,
                finished_at=build.finished_at,
                checks=[BuildCheckData.model_validate(check) for check in checks],
                scan_status=_scan_status(checks),
                finding_counts=counts.get(build.id, dict.fromkeys(SEVERITIES, 0)),
                excepted_count=excepted.get(build.id, 0),
            )
        )
    return items


# ---- 門檻 ----


async def _settings_row(session: AsyncSession, *, lock: bool = False) -> SecuritySetting:
    row = await session.get(SecuritySetting, 1, with_for_update=lock)
    if row is None:  # migration 會寫入；防禦用
        row = SecuritySetting(id=1, severity_threshold=DEFAULT_SEVERITY_THRESHOLD)
        session.add(row)
        await session.flush()
    return row


async def get_settings(session: AsyncSession, current: CurrentUser) -> SecuritySettingsData:
    row = await _settings_row(session)
    users = await _users(session, {row.updated_by})
    return SecuritySettingsData(
        severity_threshold=row.severity_threshold,
        updated_by=users.get(row.updated_by) if row.updated_by else None,
        updated_at=row.updated_at,
        can_manage=current.has(MANAGE),
    )


async def update_settings(
    session: AsyncSession, audit: AuditRecorder, current: CurrentUser, threshold: str
) -> SecuritySettingsData:
    row = await _settings_row(session, lock=True)
    previous = row.severity_threshold
    if previous != threshold:
        row.severity_threshold = threshold
        row.updated_by = current.user.id
        row.updated_at = datetime.now(UTC)
        await session.commit()
        await audit.record(
            SETTINGS_UPDATED,
            "security_settings",
            "1",
            {"changes": [{"field": "severity_threshold", "from": previous, "to": threshold}]},
        )
    else:
        await session.commit()
    await session.refresh(row)
    return await get_settings(session, current)


# ---- 例外 ----


async def _serialize_exceptions(
    session: AsyncSession, rows: Sequence[tuple[SecurityException, Application]]
) -> list[SecurityExceptionData]:
    users = await _users(session, {e.created_by for e, _ in rows} | {e.revoked_by for e, _ in rows})
    now = datetime.now(UTC)
    return [
        SecurityExceptionData(
            id=exception.id,
            application_id=application.id,
            application_code=application.code,
            application_name=application.name,
            tool=exception.tool,
            rule_id=exception.rule_id,
            package=exception.package,
            reason=exception.reason,
            expires_at=exception.expires_at,
            created_by=users.get(exception.created_by) if exception.created_by else None,
            created_at=exception.created_at,
            revoked_at=exception.revoked_at,
            revoked_by=users.get(exception.revoked_by) if exception.revoked_by else None,
            status=exception_status(exception, now),
        )
        for exception, application in rows
    ]


def _exception_query() -> Select[SecurityException, Application]:
    return select(SecurityException, Application).join(
        Application, Application.id == SecurityException.application_id
    )


async def list_exceptions(
    session: AsyncSession, application_id: uuid.UUID | None
) -> list[SecurityExceptionData]:
    stmt = _exception_query()
    if application_id is not None:
        stmt = stmt.where(SecurityException.application_id == application_id)
    rows = await session.execute(
        stmt.order_by(SecurityException.created_at.desc(), SecurityException.id)
    )
    return await _serialize_exceptions(session, [(e, a) for e, a in rows.all()])


async def _single_exception(
    session: AsyncSession, exception_id: uuid.UUID
) -> SecurityExceptionData:
    row = (
        await session.execute(
            _exception_query().where(SecurityException.id == exception_id),
            execution_options={"populate_existing": True},
        )
    ).first()
    if row is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _EXCEPTION_NOT_FOUND)
    (item,) = await _serialize_exceptions(session, [(row[0], row[1])])
    return item


def _audit_details(exception: SecurityException, application: Application) -> dict[str, Any]:
    return {
        "application_id": str(application.id),
        "application_code": application.code,
        "tool": exception.tool,
        "rule_id": exception.rule_id,
        "package": exception.package,
        "reason": exception.reason,
        "expires_at": exception.expires_at.isoformat(),
    }


async def create_exception(
    session: AsyncSession,
    audit: AuditRecorder,
    current: CurrentUser,
    payload: SecurityExceptionCreate,
) -> SecurityExceptionData:
    application = await session.get(Application, payload.application_id)
    if application is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個應用")
    now = datetime.now(UTC)
    if payload.expires_at <= now:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "到期日必須在未來")
    if payload.expires_at > now + timedelta(days=EXCEPTION_MAX_DAYS):
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, f"到期日最晚為建立後 {EXCEPTION_MAX_DAYS} 天"
        )
    exception = SecurityException(
        application_id=application.id,
        tool=payload.tool,
        rule_id=payload.rule_id,
        package=payload.package,
        reason=payload.reason,
        expires_at=payload.expires_at,
        created_by=current.user.id,
        created_at=now,  # CHECK 以 created_at 起算 90 天，用同一個時間點
        updated_at=now,
    )
    session.add(exception)
    await session.commit()
    await audit.record(
        EXCEPTION_CREATED,
        "security_exception",
        exception.id,
        _audit_details(exception, application),
    )
    return await _single_exception(session, exception.id)


async def revoke_exception(
    session: AsyncSession, audit: AuditRecorder, current: CurrentUser, exception_id: uuid.UUID
) -> SecurityExceptionData:
    row = (
        await session.execute(
            _exception_query()
            .where(SecurityException.id == exception_id)
            .with_for_update(of=SecurityException)
        )
    ).first()
    if row is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _EXCEPTION_NOT_FOUND)
    exception, application = row
    if exception.revoked_at is not None:
        raise AppError(409, ErrorCode.CONFLICT, "這筆例外已經撤銷")
    exception.revoked_at = datetime.now(UTC)
    exception.revoked_by = current.user.id
    details = _audit_details(exception, application)
    await session.commit()
    await audit.record(EXCEPTION_REVOKED, "security_exception", exception.id, details)
    return await _single_exception(session, exception.id)
