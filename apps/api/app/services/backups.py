"""備份紀錄（`backup_runs`）的共用查詢與狀態轉換；api 與 worker（`jb_one_worker.backups`）共用。

- 「進行中」：同一種類（`kind`）、queued／running 且建立時間在 `BACKUP_TIMEOUT_SECONDS` 以內。
  超過的視為中斷（worker 重啟、ops-worker 沒啟動），由 worker 下一次執行備份時改成 failed。
- 失敗一律走 `mark_failed`：寫 `backup_runs.error` 並寫稽核 `ops.backup.failed`
  （`user_id` 為 NULL，代表系統）；成功只寫 `backup_runs`。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, BackupRun
from app.services.audit import sanitize_details

ACTIVE_STATUSES = ("queued", "running")
FINISHED_STATUSES = ("succeeded", "failed")
FAILED_ACTION = "ops.backup.failed"
REQUESTED_ACTION = "ops.backup.requested"
RESOURCE_TYPE = "backup_run"
ERROR_MAX_LENGTH = 2000
# 交易層級的 advisory lock：「檢查有沒有進行中的備份＋建立新紀錄」在 api 與 worker 之間互斥
_LOCK_KEY = 4_604_601


async def lock_backup_runs(session: AsyncSession) -> None:
    """取得備份建立鎖，commit／rollback 時自動釋放。"""
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})


async def find_active_run(
    session: AsyncSession, *, kind: str, now: datetime, timeout_seconds: int
) -> BackupRun | None:
    """同一種備份有沒有進行中的；不同種類各自獨立（Gitea 與 registry 會同時跑）。"""
    since = now - timedelta(seconds=timeout_seconds)
    run: BackupRun | None = await session.scalar(
        select(BackupRun)
        .where(
            BackupRun.kind == kind,
            BackupRun.status.in_(ACTIVE_STATUSES),
            BackupRun.created_at >= since,
        )
        .order_by(BackupRun.created_at.desc())
        .limit(1)
    )
    return run


async def stale_runs(
    session: AsyncSession, *, now: datetime, timeout_seconds: int
) -> list[BackupRun]:
    since = now - timedelta(seconds=timeout_seconds)
    result = await session.scalars(
        select(BackupRun).where(BackupRun.status.in_(ACTIVE_STATUSES), BackupRun.created_at < since)
    )
    return list(result)


async def latest_finished_run(session: AsyncSession) -> BackupRun | None:
    """Dashboard「最近一次備份」：平台資料庫（`kind=postgres`）最後結束（成功或失敗）的一筆。

    Gitea 的備份（P7-h #60）排在平台資料庫之後，不算進來，免得蓋過平台資料庫的失敗。
    """
    run: BackupRun | None = await session.scalar(
        select(BackupRun)
        .where(
            BackupRun.kind == "postgres",
            BackupRun.status.in_(FINISHED_STATUSES),
            BackupRun.finished_at.is_not(None),
        )
        .order_by(BackupRun.finished_at.desc(), BackupRun.created_at.desc())
        .limit(1)
    )
    return run


def mark_failed(session: AsyncSession, run: BackupRun, error: str, *, now: datetime) -> None:
    """把紀錄改成 failed 並加一筆稽核（同一個交易，由呼叫端 commit）。"""
    message = error.strip() or "備份失敗（沒有錯誤訊息）"
    run.status = "failed"
    run.error = message[:ERROR_MAX_LENGTH]
    run.finished_at = now
    if run.started_at is None:
        run.started_at = now
    details: dict[str, Any] = {
        "kind": run.kind,
        "trigger": run.trigger,
        "error": run.error,
        "location": run.location,
        "requested_by": run.requested_by,
    }
    session.add(
        AuditLog(
            user_id=None,
            action=FAILED_ACTION,
            resource_type=RESOURCE_TYPE,
            resource_id=str(run.id),
            details=sanitize_details(details),
        )
    )
