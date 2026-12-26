"""備份的 Celery 任務（佇列 `ops`）。

- `run_scheduled_backup`：beat 每日呼叫。
- `run_backup(run_id)`：`POST /api/v1/ops/backups/run` 建好 queued 紀錄後排入（`enqueue_backup`）。
回傳值是結果（succeeded／failed／skipped）；備份失敗不丟例外（已寫進 `backup_runs` 與稽核），
避免 Celery 重送造成重複備份。
"""

from __future__ import annotations

import uuid

from jb_one_worker._async import run_sync
from jb_one_worker.backups.schedule import OPS_QUEUE, RUN_BACKUP, RUN_SCHEDULED_BACKUP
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
