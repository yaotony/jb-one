"""異常紀錄相關的 Celery 路由與 beat 排程（`create_celery_app` 讀入，與備份的排程合併）。

- 任務一律走 `ops` 佇列（compose 服務 `ops-worker`，內嵌 beat、只能一個實例）。
- `jb_one.ops.scan_incidents`：每 `OPS_MONITOR_INTERVAL_SECONDS` 秒掃描任務卡住與熔斷。
- `jb_one.ops.sync_alert_rules`：每 `OPS_RULES_SYNC_INTERVAL_SECONDS` 秒重新產生規則檔（內容
  沒變且上次 reload 成功就不動作）；IT Admin 改規則時 API 也會立刻排一次。
- `jb_one.ops.purge_api_calls`：每小時刪除超過 `API_CALL_RETENTION_DAYS` 天的應用 API 金鑰呼叫紀錄
  （P6-d2 #67）。
- `jb_one.observe_production`（P7-h #60）：每 `PROD_OBSERVATION_INTERVAL_SECONDS` 秒一輪觀察期與應用
  健康檢查。**排到 `agents` 佇列**（一般 worker 執行；它有 runtime 內部介面與正式回復的設定），
  beat 仍在 ops-worker；`expires` 等於間隔，worker 忙不過來時舊的一輪直接丟掉。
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
PURGE_API_CALLS = "jb_one.ops.purge_api_calls"
PURGE_API_CALLS_ENTRY = "ops-purge-api-calls"
PURGE_API_CALLS_INTERVAL_SECONDS = 3600
OBSERVE_PRODUCTION = "jb_one.observe_production"
OBSERVE_ENTRY = "app-observation"
AGENTS_QUEUE = "agents"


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
            PURGE_API_CALLS_ENTRY: {
                "task": PURGE_API_CALLS,
                "schedule": timedelta(seconds=PURGE_API_CALLS_INTERVAL_SECONDS),
                "options": {"queue": OPS_QUEUE, "expires": PURGE_API_CALLS_INTERVAL_SECONDS},
            },
            OBSERVE_ENTRY: {
                "task": OBSERVE_PRODUCTION,
                "schedule": timedelta(seconds=config.prod_observation_interval_seconds),
                "options": {
                    "queue": AGENTS_QUEUE,
                    "expires": config.prod_observation_interval_seconds,
                },
            },
        },
    }
