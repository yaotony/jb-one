"""備份的 Celery 任務（佇列 `ops`）。

- `run_scheduled_backup`：beat 每日呼叫；平台資料庫之後準備 `<BACKUP_DIR>/gitea/` 並派
  `run_gitea_backup`（P7-h #60）到 `gitea-backup` 佇列（只有 compose 服務 `gitea-backup-worker`
  消費，它以 Gitea 的 uid 1000 唯讀讀取 gitea-data／gitea-config）。
  同樣準備 `<BACKUP_DIR>/registry/` 並派 `run_registry_backup`（#159）到 `registry-backup` 佇列。
- `run_backup(run_id)`：`POST /api/v1/ops/backups/run` 建好 queued 紀錄後排入（`enqueue_backup`）。
- `run_app_backup(job)`：正式部署前備份應用的正式 schema（P5-e1 #139，`enqueue_app_backup`）；
  結果寫進 Redis，由部署任務輪詢。
回傳值是結果（succeeded／failed／skipped）；備份失敗不丟例外（已寫進 `backup_runs` 與稽核），
避免 Celery 重送造成重複備份。
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from jb_one_worker._async import run_sync
from jb_one_worker.backups.app_schema import run_app_backup as execute_app_backup
from jb_one_worker.backups.gitea import prepare_gitea_dir
from jb_one_worker.backups.registry import prepare_registry_dir
from jb_one_worker.backups.schedule import (
    GITEA_BACKUP_QUEUE,
    OPS_QUEUE,
    REGISTRY_BACKUP_QUEUE,
    RUN_APP_BACKUP,
    RUN_BACKUP,
    RUN_GITEA_BACKUP,
    RUN_REGISTRY_BACKUP,
    RUN_SCHEDULED_BACKUP,
)
from jb_one_worker.backups.service import (
    execute_gitea,
    execute_queued,
    execute_registry,
    execute_scheduled,
    overridden_settings,
)
from jb_one_worker.backups.settings import load_backup_settings
from jb_one_worker.celery_app import celery_app

logger = get_logger(__name__)


@celery_app.task(name=RUN_SCHEDULED_BACKUP)
def run_scheduled_backup() -> str:
    status = run_sync(execute_scheduled())
    _dispatch_gitea_backup()
    _dispatch_registry_backup()
    return status


def _dispatch_gitea_backup() -> None:
    """平台資料庫之後換 Gitea（P7-h #60）：ops-worker 準備目錄，交給 gitea-backup-worker。

    派不出去只記日誌（下一次排程會再試）；Gitea 備份的結果看 `backup_runs.kind=gitea`。
    """
    try:
        settings = overridden_settings() or load_backup_settings()
        if not settings.gitea_backup_enabled:
            return
        prepare_gitea_dir(Path(settings.backup_dir))
        enqueue_gitea_backup()
    except Exception:
        logger.exception("gitea_backup_dispatch_failed")


def _dispatch_registry_backup() -> None:
    """同樣的做法派 registry 備份（#159）；結果看 `backup_runs.kind=registry`。"""
    try:
        settings = overridden_settings() or load_backup_settings()
        if not settings.registry_backup_enabled:
            return
        prepare_registry_dir(Path(settings.backup_dir))
        enqueue_registry_backup()
    except Exception:
        logger.exception("registry_backup_dispatch_failed")


@celery_app.task(name=RUN_REGISTRY_BACKUP)
def run_registry_backup() -> str:
    """打包內部 registry（`registry-backup` 佇列，只有 registry-backup-worker 消費）。"""
    return run_sync(execute_registry("scheduled"))


def enqueue_registry_backup() -> None:
    run_registry_backup.apply_async(queue=REGISTRY_BACKUP_QUEUE)


@celery_app.task(name=RUN_GITEA_BACKUP)
def run_gitea_backup() -> str:
    """打包 Gitea（`gitea-backup` 佇列，只有 gitea-backup-worker 消費）。"""
    return run_sync(execute_gitea("scheduled"))


def enqueue_gitea_backup() -> None:
    run_gitea_backup.apply_async(queue=GITEA_BACKUP_QUEUE)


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
