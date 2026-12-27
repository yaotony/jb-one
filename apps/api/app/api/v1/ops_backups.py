"""`/api/v1/ops/backups`：資料庫備份紀錄與手動觸發（維運中心，#46）。

| 端點 | 權限 |
|---|---|
| `GET /ops/backups` | `ops.backups.read`（System Admin、IT Admin、Auditor） |
| `POST /ops/backups/run` | `ops.backups.manage`（System Admin、IT Admin） |

手動觸發：建一筆 queued 紀錄、寫稽核 `ops.backup.requested`，交給 `ops-worker`（Celery 佇列
`ops`）執行；已有進行中的備份回 409。佇列不可用時紀錄改 failed（寫稽核 `ops.backup.failed`）
並回 503；備份失敗同時建立異常紀錄（規則 `backup_failed`，#48）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.backup_config import load_backup_config
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import BackupRun
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.ops import BackupKind, BackupRunItem, BackupStatus
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.backups import (
    REQUESTED_ACTION,
    RESOURCE_TYPE,
    find_active_run,
    lock_backup_runs,
    mark_failed,
)
from app.services.incidents import publish_events
from app.services.internal_incidents import report_backup_failure

logger = get_logger(__name__)

router = APIRouter(prefix="/ops/backups", tags=["ops-backups"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("ops.backups.read"))]
ManageUser = Annotated[CurrentUser, Depends(require_permissions("ops.backups.manage"))]

_QUEUE_UNAVAILABLE = "背景工作佇列暫時無法使用，備份沒有開始；請稍後再試"


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _enqueue(request: Request, run: BackupRun) -> None:
    """交給 ops-worker；測試可用 `app.state.enqueue_backup` 換掉（與 AI 任務相同做法）。"""
    enqueue = getattr(request.app.state, "enqueue_backup", None)
    if enqueue is None:
        from jb_one_worker.backups.tasks import enqueue_backup

        enqueue = enqueue_backup
    enqueue(run.id)


@router.get(
    "", response_model=SuccessResponse[list[BackupRunItem]], responses=_errors(401, 403, 422)
)
async def list_backups(
    _: ReadUser,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 20,
    status: Annotated[BackupStatus | None, Query()] = None,
    kind: Annotated[BackupKind | None, Query()] = None,
) -> SuccessResponse[list[BackupRunItem]]:
    """備份紀錄，新的在前（建立時間）。"""
    conditions = []
    if status is not None:
        conditions.append(BackupRun.status == status)
    if kind is not None:
        conditions.append(BackupRun.kind == kind)
    total = (
        await session.scalar(select(func.count()).select_from(BackupRun).where(*conditions)) or 0
    )
    rows = await session.scalars(
        select(BackupRun)
        .where(*conditions)
        .order_by(BackupRun.created_at.desc(), BackupRun.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    return SuccessResponse(
        data=[BackupRunItem.model_validate(run) for run in rows],
        meta={"page": page, "page_size": page_size, "total": total},
    )


@router.post(
    "/run",
    status_code=202,
    response_model=SuccessResponse[BackupRunItem],
    responses=_errors(401, 403, 409, 503),
)
async def run_backup(
    request: Request, current: ManageUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[BackupRunItem]:
    """手動觸發一次平台資料庫備份；回傳 queued 的紀錄，結果看 `GET /ops/backups`。"""
    config = load_backup_config()
    now = datetime.now(UTC)
    await lock_backup_runs(session)
    active = await find_active_run(
        session, kind="postgres", now=now, timeout_seconds=config.backup_timeout_seconds
    )
    if active is not None:
        raise AppError(
            409,
            ErrorCode.CONFLICT,
            "已有備份正在進行，請等它完成後再試",
            details=[{"backup_run_id": str(active.id), "status": active.status}],
        )
    run = BackupRun(
        kind="postgres", status="queued", trigger="manual", requested_by=current.user.id
    )
    session.add(run)
    await session.commit()
    await audit.record(REQUESTED_ACTION, RESOURCE_TYPE, run.id, {"kind": run.kind})

    try:
        _enqueue(request, run)
    except Exception:
        logger.exception("backup_enqueue_failed", backup_run_id=str(run.id))
        await session.refresh(run)
        if run.status == "queued":
            mark_failed(session, run, _QUEUE_UNAVAILABLE, now=datetime.now(UTC))
            events = await report_backup_failure(session, run)  # 異常紀錄（#48）
            await session.commit()
            await publish_events(request.app.state.redis.client, events)
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, _QUEUE_UNAVAILABLE) from None

    # eager 模式（測試）下任務已在同一個請求裡跑完，重新讀取最新狀態
    await session.refresh(run)
    return SuccessResponse(data=BackupRunItem.model_validate(run))
