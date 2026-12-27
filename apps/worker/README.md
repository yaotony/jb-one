# apps/worker（`jb-one-worker`）

Celery worker：執行 Agent 任務（#27）。與 apps/api 同一個 image、同一個環境（需要 `app.models`、
`app.services`），compose 服務 `worker` 只換 command：

```bash
celery -A jb_one_worker.celery_app worker --loglevel=INFO --queues=agents
```

- broker／result backend：Redis（`REDIS_URL`）；長任務狀態一律寫 PostgreSQL。
- `tasks.run_agent_task(task_id)`：api 建完任務樹後 `delay()`。
- `backups/`（#46）：平台資料庫每日備份。任務走 `ops` 佇列，只由 compose 服務 `ops-worker`
  （`celery ... worker --beat --queues=ops --concurrency=1`，內嵌 beat、掛備份 volume）執行；
  `commands.BackupCommands` 是外部命令介面（pg_dump、列檔、刪檔），測試用 `testing.FakeBackupCommands`
  與 `service.override_backups(...)` 注入；`python -m jb_one_worker.backups run|drill` 立即備份／還原演練。
  環境變數 `BACKUP_ENABLED`、`BACKUP_DIR`、`BACKUP_SCHEDULE`、`BACKUP_TIMEZONE`、`BACKUP_RETENTION_DAYS`、
  `BACKUP_TIMEOUT_SECONDS`，說明見 `docs/OPERATIONS.md`〈備份與還原〉。備份失敗時同時建立異常紀錄（#48）。
- `ops_monitor/`（#48）：異常紀錄的 worker 端，同樣走 `ops` 佇列（`ops-worker` 內嵌 beat）。
  `monitor.scan_once`（每 `OPS_MONITOR_INTERVAL_SECONDS`）偵測 Agent 任務卡住（執行超過逾時 × 倍數）與
  AI Gateway 熔斷；`monitor.after_stage_failure` 由 runner 在階段失敗後呼叫（同一個 Agent 連續失敗、熔斷）；
  `rules_sync.sync_alert_rules`（每 `OPS_RULES_SYNC_INTERVAL_SECONDS`，以及 API 改規則後立即）依
  `alert_rules` 產生 Prometheus rules 檔並 reload。規則檔寫入（`RulesWriter`）與 Prometheus
  （`app.services.ops_clients.PrometheusClient`）都是介面，測試用 `testing.FakeRulesWriter`、
  `app.services.ops_testing.FakePrometheus` 與 `tasks.override_ops_monitor(...)` 注入。
- `maintenance/`（#57）：A12 Maintenance Agent 的診斷任務。`tasks.run_diagnosis_task`
  （`jb_one.maintenance.run_diagnosis`，走 `agents` 佇列、共用同時執行上限）；`runner.DiagnosisRunner`
  跑 A12 的 LangGraph 圖（逾時＝任務 `timeout_seconds`），結束後收尾異常（沒有自動修復就轉
  waiting_human；逾時、預算用完、取消、錯誤寫「診斷未完成」）；`runtime.DbMaintenanceRuntime` 是
  `MaintenanceRuntime` 的實作（Loki／Prometheus／部署紀錄經 `app.services.ops_clients`、任務中繼資料、
  白名單動作經 `app.services.remediation`）。自動排診斷在 `ops_monitor.monitor.schedule_diagnoses`
  （`scan_once` 最後一步）。測試用 `overrides.override_maintenance(clients=…, enqueue=…)` 注入假實作。
- `observation.py`（P7-h #60）：正式發布後的觀察期與已發布應用的健康檢查。`start_observation` 由
  `production_release.after_production_deployment` 在正式發布成功後呼叫；`observe_once` 是 beat 每
  `PROD_OBSERVATION_INTERVAL_SECONDS` 排到 `agents` 佇列的 `jb_one.observe_production`（`observation_tasks.py`），
  檢查 runtime 應用健康與服務健康（探測派到 sandbox 佇列），連續失敗呼叫 `production.rollback_production`
  （`triggered_by=maintenance`）或開異常；觀察期以外建立 `app_unhealthy`／`code_service_unhealthy`。
  狀態機 `decide` 是純函式。說明見 `docs/OPERATIONS.md`〈發布後的觀察期〉。
- `ops_monitor.monitor.deliver_notifications`（P7-h #60）：`scan_once` 的最後一步，寄出異常的 Teams／Email
  待寄清單（`app.services.incident_delivery`）。
- `backups/gitea.py`（P7-h #60）：Gitea 的每日打包與還原演練。任務 `jb_one.backup.gitea` 走 `gitea-backup`
  佇列，只由 compose 服務 `gitea-backup-worker`（uid 1000、唯讀掛載 gitea-data／gitea-config）消費；
  `python -m jb_one_worker.backups gitea-prepare|gitea|gitea-drill`。
- `backups/registry.py`（#159）：內部 registry（程式碼服務 image）的每日打包與還原演練。任務
  `jb_one.backup.registry` 走 `registry-backup` 佇列，只由 compose 服務 `registry-backup-worker`（唯讀掛載
  registry-data）消費；`python -m jb_one_worker.backups registry-prepare|registry|registry-drill|registry-restore`。
- `runner.TaskRunner`：父任務 queued → running → 逐階段跑 Agent → 依子任務彙總成 succeeded／failed；
  每次轉換寫 `task_events` 並 `PUBLISH project:{id}`（SSE）。
- `agent_runtime.DbAgentRuntime`：`AgentRuntime` 的資料庫實作；模型呼叫補上 metadata 與任務預算，
  Token／成本累加到 `agent_executions` 並推 `usage.updated`。
- `concurrency`（#29）：全平台同時執行上限 `AI_MAX_CONCURRENT_TASKS`（預設 10）。Redis sorted set
  `{TASK_REDIS_KEY_PREFIX}:running`（成員＝執行中的父任務、分數＝過期時間：父任務逾時＋120 秒，worker
  當掉沒釋放也會回收）；滿了任務留在 queued、`result.queue_position`＝第幾位並推 `task.status`；
  任務結束（成功、失敗、取消、接管、等待回覆）釋放名額，依建立時間（FIFO）派送下一個排隊的任務。
- 取消／接管（#29）：API 設 `cancel_requested`；runner 在每個階段開始前、`DbAgentRuntime` 在每次模型
  呼叫前檢查，停止後整棵任務樹轉 cancelled（接管由 API 直接轉 handed_over），不再呼叫 Provider。
- Token 預算與逾時（#29）：每次模型呼叫前把剩餘預算（`budget_tokens − 本次執行已用`）放進
  `task_budget_remaining_tokens`；呼叫後超過預算、或 Gateway 回 `AI_BUDGET_EXCEEDED` → failed
  `budget_exceeded`（每月上限 → `monthly_budget_exceeded`）；階段逾時＝子任務 `timeout_seconds`
  （runner 自己計時）→ failed `timeout`。重新執行後每次執行各有完整預算。
  失敗原因的人話與建議見 `app/services/task_failures.py`。
- `observability`（#45）：worker 啟動時套用與 api 相同的 JSON 日誌；api 發佈任務時把 `request_id` 寫進
  訊息 header，worker 執行時綁回日誌上下文（另帶 `celery_task_id`、`task_id`、`agent_code`）；Celery 指標
  `jb_one_celery_*`；主程序在 `WORKER_METRICS_PORT`（預設 9808，0＝關閉）開指標 server，prefork 子程序經
  `PROMETHEUS_MULTIPROC_DIR` 彙總，存取規則與 api 的 `/metrics` 相同（`METRICS_ALLOWED_CIDRS`＋`METRICS_TOKEN`）。
- 測試：`CELERY_TASK_ALWAYS_EAGER=1`（或 `celery_app.conf.task_always_eager = True`）在呼叫端同步執行；
  `runtime.override_runtime(settings=…, gateway_factory=…)` 注入假 Provider（見 `apps/api/tests/task_helpers.py`）。

環境變數：`DATABASE_URL`、`REDIS_URL`、`ATTACHMENT_ROOT`（讀圖片附件）、AI Gateway 的 `ANTHROPIC_*`／`AI_*`、
`ENGINE_VERSION`（image build 時寫入）、`AI_MAX_CONCURRENT_TASKS`、`TASK_REDIS_KEY_PREFIX`（預設 `jb-one:tasks`）、
`LOG_LEVEL`、`METRICS_TOKEN`、`METRICS_ALLOWED_CIDRS`、`WORKER_METRICS_PORT`、`PROMETHEUS_MULTIPROC_DIR`（compose 設成 tmpfs 底下的目錄）。

## 事件投遞程序（#69）

`python -m jb_one_worker.dispatcher`（compose 服務 `event-dispatcher`，同一個 image）：把 `event_outbox`
的事件簽章後 POST 到 n8n。獨立程序、不是 Celery 任務（Agent 任務會占滿 worker 名額好幾分鐘）。
認領用 `FOR UPDATE SKIP LOCKED`＋租約，at-least-once；5xx／404／429／逾時／連線失敗指數退避、
其他 4xx 標 failed；連續失敗寫稽核 `automation.delivery_failed`、恢復寫 `automation.delivery_recovered`。
邏輯在 `app/services/event_delivery.py`，設定 `DATABASE_URL`、`N8N_WEBHOOK_URL`、`N8N_WEBHOOK_SECRET`、
`AUTOMATION_*`（不需要 Redis）。每一輪更新 `/tmp/jb-one-event-dispatcher.heartbeat` 給 healthcheck。

## sandbox-worker（P4-c #51）

同一個套件、同一個 image，compose 服務 `sandbox-worker` 只聽 `sandbox` 佇列：

```bash
celery -A jb_one_worker.celery_app worker --loglevel=INFO --queues=sandbox --hostname=sandbox@%h
```

- `service_deploy_tasks`：啟動與清理程式碼服務 container（P4-f #54），以及 P7-h（#60）的
  `run_service_restart`（白名單動作 `restart_code_service`）與 `run_service_probe`（觀察期的服務健康探測）。
- `build_tasks.run_code_service_build(build_id)`：api 建好 `queued` 的建置後 `enqueue_build()`（`celery_app.TASK_ROUTES`
  固定送到 `sandbox` 佇列，一般 worker 拿不到）。
- `builds.BuildRunner`：建置狀態機 `queued → building → checking → passed | failed`、`build.*` 事件、建置日誌、
  Gitea 狀態檢查；`release_and_dispatch` 管全平台併發上限 `SANDBOX_MAX_CONCURRENT_BUILDS`（Redis sorted set
  `{BUILD_REDIS_KEY_PREFIX}:running`／`:waiting`，滿了維持 queued、名額空出依建立時間派送）。
- `build_runtime.BuildWorkerSettings`：只有 `DATABASE_URL`、`REDIS_URL`、`SECRETS_ENCRYPTION_KEY`、`GITEA_URL`
  等必要設定，**沒有** Gitea 管理 token、JWT、簽章主金鑰、Anthropic key 的欄位；Gitea 一律用該應用 repo 的
  Agent token（`default_git_factory`）。Sandbox 本身的設定在 `jb_one_sandbox.SandboxSettings`（`SANDBOX_*`）。
- 測試：`build_runtime.override_build_runtime(settings=…, sandbox=…, git_factory=…, runner_factory=…)` 注入
  `FakeGitClient` 與 `jb_one_sandbox.testing.FakeSandbox`（見 `apps/api/tests/test_code_services.py`）。

## 應用部署（#82）

`deploy_tasks.py`、`deploys.py`、`deploy_runtime.py`：把應用版本部署到測試環境。任務 `jb_one.run_app_deployment`
**走預設的 `agents` 佇列**（一般 worker 只消費 `agents`，不需要另開 worker；`celery_app` 的 `include` 已加入）。

- api 的 `POST /applications/{id}/deployments` 建好 `queued` 的部署後呼叫 `enqueue_deployment(deployment_id)`。
- `deploys.run_deployment(deployment_id) -> str`：鎖住 `deployments`，非 `queued` 回 `skipped`；轉 `running` 後呼叫
  runtime 的 `POST /runtime/internal/deployments`（`Authorization: Bearer <RUNTIME_INTERNAL_SECRET>`、帶 `deployment_id`）。
  `applied`／`noop` → 同一個交易把部署標 `succeeded` 並存 `plan`、應用 `test_version_id` 指向目標版本且狀態改 `testing`、
  目標版本 `deployed`、其他 `deployed` 的版本改 `superseded`；commit 後 publish `jb-one:runtime:app-invalidated`
  讓 runtime 的快取立刻失效。`rejected`（破壞性變更）→ 部署 `failed`，日誌列出欄位，版本與應用不動。HTTP 錯誤或例外 →
  `failed`，日誌只記 `error_code` 與例外類別名稱（不寫 URL 或密鑰）。不論結果都寫稽核 `application.deployed`。
- **可插入的步驟**：runtime 套用 schema 成功之後、切換測試版本之前，`DeploymentRunner(resources, steps=[...])` 依序執行每個 `DeployStep`（`async def __call__(ctx: DeployContext)`）。步驟可以在 `ctx.plan` 加自己的段落（例如 #54 的 `services`）、在 `ctx.log` 加日誌；丟 `DeployStepError` 時部署 `failed`、不切換測試版本（已套用的加法 DDL 保留）。目前沒有任何步驟。
- **worker 中途死掉時，`running` 的部署不會自動標成失敗**（目前不處理；重送的任務看到不是 `queued` 就略過）。
- `deploy_runtime.DeployWorkerSettings`：`DATABASE_URL`、`REDIS_URL`、`RUNTIME_INTERNAL_URL`（預設 `http://runtime:8001`）、
  `RUNTIME_INTERNAL_SECRET`（必填）、`RUNTIME_DEPLOY_TIMEOUT_SECONDS`（預設 120）。**沒有** `runtime`／`runtime_admin`
  資料庫角色的密碼：應用 schema 的 DDL 一律由 runtime 執行。
- 測試：`deploy_runtime.override_deploy_runtime(settings=…, client_factory=…)`；`client_factory` 回傳 `httpx.AsyncClient`
  的 async context manager，**在 worker 自己的 event loop 裡呼叫**（`_async.run_sync` 在測試中會開新執行緒與新 loop），
  所以測試在 factory 裡建 runtime app 與 `httpx.ASGITransport`（見 `apps/api/tests/test_deploy_worker.py`）。

## 維運報告（#59）

`ops_reports/`：每週一與每月 1 日 `OPS_REPORT_SCHEDULE` 產生上一個完整的週／月報告（任務 `jb_one.ops.report.weekly`／`monthly`，`ops` 佇列，`ops-worker` 內嵌 beat）。產生邏輯在 `app.services.ops_reports`（api 手動產生共用）；同一期間已有排程報告就回傳 `skipped`。測試用 `tasks.override_ops_reports(clients=…, config=…, sources=…, now=…)` 注入假外部來源與現在時間。說明見 `docs/OPERATIONS.md`〈維運報告〉。
