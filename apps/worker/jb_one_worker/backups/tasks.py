"""備份的 Celery 任務（佇列 `ops`）。

- `run_scheduled_backup`：beat 每日呼叫。
- `run_backup(run_id)`：`POST /api/v1/ops/backups/run` 建好 queued 紀錄後排入（`enqueue_backup`）。
- `run_app_backup(job)`：正式部署前備份應用的正式 schema（P5-e1 #139，`enqueue_app_backup`）；
  結果寫進 Redis，由部署任務輪詢。
回傳值是結果（succeeded／failed／skipped）；備份失敗不丟例外（已寫進 `backup_runs` 與稽核），
避免 Celery 重送造成重複備份。
"""

from __future__ import annotations

import uuid
from typing import Any

from jb_one_worker._async import run_sync
from jb_one_worker.backups.app_schema import run_app_backup as execute_app_backup
from jb_one_worker.backups.schedule import (
    OPS_QUEUE,
    RUN_APP_BACKUP,
    RUN_BACKUP,
    RUN_SCHEDULED_BACKUP,
)
from jb_one_worker.backups.service import execute_queued, execute_scheduled
from jb_one_worker.celery_app import celery_app


@celery_app.task(name=RUN_SCHEDULED_BACKUP)
def run_scheduled_backup() -> str:
    return run_sync(execute_scheduled())


@celery_app.task(name=RUN_BACKUP)
def run_backup(run_id: str) -> str:
    return run_sync(execute_queued(uuid.UUID(run_id)))


def enqueue_backup(run_id: uuid.UUID) -> None:
    run_backup.apply_async(args=(str(run_id),), queue=OPS_QUEUE)


@celery_app.task(name=RUN_APP_BACKUP)
def run_app_backup(job: dict[str, Any]) -> str:
    return run_sync(execute_app_backup(job))


def enqueue_app_backup(job: dict[str, Any]) -> None:
    run_app_backup.apply_async(args=(job,), queue=OPS_QUEUE)
