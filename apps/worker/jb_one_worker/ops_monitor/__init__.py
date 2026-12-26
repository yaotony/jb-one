"""異常紀錄的 worker 端（#48）：偵測平台內部事件、產生 Prometheus 告警規則檔並 reload。

- `monitor`：定期掃描（beat，`OPS_MONITOR_INTERVAL_SECONDS`）Agent 任務卡住、AI Gateway 熔斷；
  另提供 runner 在階段失敗時呼叫的 `after_stage_failure`（同一個 Agent 連續失敗、熔斷）。
  備份失敗由 `jb_one_worker.backups.service` 直接呼叫 `app.services.internal_incidents`。
- `rules_sync`：依 `alert_rules` 產生 rules 檔、寫到與 Prometheus 共用的 volume、呼叫 `/-/reload`
  （`RulesWriter`／`PrometheusClient` 兩個介面，測試換成假實作）。
- `tasks`：Celery 任務（佇列 `ops`，compose 服務 `ops-worker`）；`schedule`：beat 排程。
- `testing`：`FakeRulesWriter`。
"""
