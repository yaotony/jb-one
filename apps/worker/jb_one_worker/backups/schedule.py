"""備份的 Celery 路由與 beat 排程（`create_celery_app` 讀入）。

- 備份任務一律走 `ops` 佇列，只有 compose 服務 `ops-worker` 消費（它掛著備份 volume、
  內嵌 beat）；執行 Agent 任務的 `worker`（佇列 `agents`）不會接到備份。
- Gitea 的打包（`jb_one.backup.gitea`，P7-h #60）例外：走 `gitea-backup` 佇列，由每日備份任務在平台
  資料庫之後派出。
- registry 的打包（`jb_one.backup.registry`，#159）同樣走自己的 `registry-backup` 佇列。
- 每日一次：`BACKUP_SCHEDULE`（HH:MM）以 `BACKUP_TIMEZONE` 解讀（設成 Celery 的 `timezone`；
  `enable_utc` 維持預設，只影響 crontab 的解讀）。`BACKUP_ENABLED=false` 時不排程。
"""

from __future__ import annotations

from typing import Any

from celery.schedules import crontab

from app.core.backup_config import BackupConfig

OPS_QUEUE = "ops"
RUN_SCHEDULED_BACKUP = "jb_one.backup.scheduled"
RUN_BACKUP = "jb_one.backup.run"
RUN_APP_BACKUP = "jb_one.backup.app_schema"  # 正式部署前的應用 schema 備份（P5-e1 #139）
# Gitea 的每日打包（P7-h #60）：要以 Gitea 的 uid 讀檔，只有 gitea-backup-worker 消費這個佇列
RUN_GITEA_BACKUP = "jb_one.backup.gitea"
GITEA_BACKUP_QUEUE = "gitea-backup"
# 內部 registry 的每日打包（#159）：只有唯讀掛載 registry-data 的 registry-backup-worker 消費
RUN_REGISTRY_BACKUP = "jb_one.backup.registry"
REGISTRY_BACKUP_QUEUE = "registry-backup"
BEAT_ENTRY = "platform-database-backup"


def backup_celery_settings(config: BackupConfig) -> dict[str, Any]:
    schedule: dict[str, Any] = {}
    if config.backup_enabled:
        schedule[BEAT_ENTRY] = {
            "task": RUN_SCHEDULED_BACKUP,
            "schedule": crontab(hour=config.schedule_hour, minute=config.schedule_minute),
            "options": {"queue": OPS_QUEUE},
        }
    return {
        # 完全相符的名稱優先於萬用字元（Celery MapRoute）
        "task_routes": {
            RUN_GITEA_BACKUP: {"queue": GITEA_BACKUP_QUEUE},
            RUN_REGISTRY_BACKUP: {"queue": REGISTRY_BACKUP_QUEUE},
            "jb_one.backup.*": {"queue": OPS_QUEUE},
        },
        "beat_schedule": schedule,
        "timezone": config.backup_timezone,
    }
