# apps/worker（`jb-one-worker`）

Celery worker：執行 Agent 任務（#27）。與 apps/api 同一個 image、同一個環境（需要 `app.models`、
`app.services`），compose 服務 `worker` 只換 command：

```bash
celery -A jb_one_worker.celery_app worker --loglevel=INFO --queues=agents
```

- broker／result backend：Redis（`REDIS_URL`）；長任務狀態一律寫 PostgreSQL。
- `tasks.run_agent_task(task_id)`：api 建完任務樹後 `delay()`。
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
- 測試：`CELERY_TASK_ALWAYS_EAGER=1`（或 `celery_app.conf.task_always_eager = True`）在呼叫端同步執行；
  `runtime.override_runtime(settings=…, gateway_factory=…)` 注入假 Provider（見 `apps/api/tests/task_helpers.py`）。

環境變數：`DATABASE_URL`、`REDIS_URL`、`ATTACHMENT_ROOT`（讀圖片附件）、AI Gateway 的 `ANTHROPIC_*`／`AI_*`、
`ENGINE_VERSION`（image build 時寫入）、`AI_MAX_CONCURRENT_TASKS`、`TASK_REDIS_KEY_PREFIX`（預設 `jb-one:tasks`）。

## sandbox-worker（P4-c #51）

同一個套件、同一個 image，compose 服務 `sandbox-worker` 只聽 `sandbox` 佇列：

```bash
celery -A jb_one_worker.celery_app worker --loglevel=INFO --queues=sandbox --hostname=sandbox@%h
```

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
