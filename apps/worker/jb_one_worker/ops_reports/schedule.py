"""維運報告的 Celery 排程（`create_celery_app` 讀入，與備份、異常偵測的排程合併）。

- 每週一、每月 1 日的 `OPS_REPORT_SCHEDULE`（HH:MM）產生「上一個完整的週／月」的報告；時間以
  Celery 時區解讀（即 `BACKUP_TIMEZONE`）。`OPS_REPORT_ENABLED=false` 時不排程（手動產生不受影響）。
- 任務走 `ops` 佇列（名稱在 `jb_one.ops.*` 底下，路由沿用 ops_monitor 的設定）。
"""

from __future__ import annotations

from typing import Any

from celery.schedules import crontab

from app.core.ops_config import OpsConfig
from jb_one_worker.backups.schedule import OPS_QUEUE

WEEKLY_REPORT = "jb_one.ops.report.weekly"
MONTHLY_REPORT = "jb_one.ops.report.monthly"
WEEKLY_ENTRY = "ops-report-weekly"
MONTHLY_ENTRY = "ops-report-monthly"


def ops_reports_celery_settings(config: OpsConfig) -> dict[str, Any]:
    schedule: dict[str, Any] = {}
    if config.ops_report_enabled:
        options = {"queue": OPS_QUEUE}
        schedule[WEEKLY_ENTRY] = {
            "task": WEEKLY_REPORT,
            "schedule": crontab(
                day_of_week=1, hour=config.report_hour, minute=config.report_minute
            ),
            "options": options,
        }
        schedule[MONTHLY_ENTRY] = {
            "task": MONTHLY_REPORT,
            "schedule": crontab(
                day_of_month=1, hour=config.report_hour, minute=config.report_minute
            ),
            "options": options,
        }
    return {"task_routes": {"jb_one.ops.*": {"queue": OPS_QUEUE}}, "beat_schedule": schedule}
