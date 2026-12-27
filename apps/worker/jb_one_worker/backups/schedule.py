"""備份的 Celery 路由與 beat 排程（`create_celery_app` 讀入）。

- 備份任務一律走 `ops` 佇列，只有 compose 服務 `ops-worker` 消費（它掛著備份 volume、
  內嵌 beat）；執行 Agent 任務的 `worker`（佇列 `agents`）不會接到備份。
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
        "task_routes": {"jb_one.backup.*": {"queue": OPS_QUEUE}},
        "beat_schedule": schedule,
        "timezone": config.backup_timezone,
    }
