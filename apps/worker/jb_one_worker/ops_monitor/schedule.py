"""異常紀錄相關的 Celery 路由與 beat 排程（`create_celery_app` 讀入，與備份的排程合併）。

- 任務一律走 `ops` 佇列（compose 服務 `ops-worker`，內嵌 beat、只能一個實例）。
- `jb_one.ops.scan_incidents`：每 `OPS_MONITOR_INTERVAL_SECONDS` 秒掃描任務卡住與熔斷。
- `jb_one.ops.sync_alert_rules`：每 `OPS_RULES_SYNC_INTERVAL_SECONDS` 秒重新產生規則檔（內容
  沒變且上次 reload 成功就不動作）；IT Admin 改規則時 API 也會立刻排一次。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.core.ops_config import OpsConfig
from jb_one_worker.backups.schedule import OPS_QUEUE

SCAN_INCIDENTS = "jb_one.ops.scan_incidents"
SYNC_ALERT_RULES = "jb_one.ops.sync_alert_rules"
SCAN_ENTRY = "ops-scan-internal-incidents"
SYNC_ENTRY = "ops-sync-alert-rules"


def ops_monitor_celery_settings(config: OpsConfig) -> dict[str, Any]:
    return {
        "task_routes": {"jb_one.ops.*": {"queue": OPS_QUEUE}},
        "beat_schedule": {
            SCAN_ENTRY: {
                "task": SCAN_INCIDENTS,
                "schedule": timedelta(seconds=config.ops_monitor_interval_seconds),
                "options": {"queue": OPS_QUEUE, "expires": config.ops_monitor_interval_seconds},
            },
            SYNC_ENTRY: {
                "task": SYNC_ALERT_RULES,
                "schedule": timedelta(seconds=config.ops_rules_sync_interval_seconds),
                "options": {"queue": OPS_QUEUE, "expires": config.ops_rules_sync_interval_seconds},
            },
        },
    }
