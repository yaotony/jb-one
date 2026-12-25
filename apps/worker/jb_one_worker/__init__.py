"""背景 worker（Celery）：執行 Agent 任務（#27）。

- `celery_app`：Celery 應用（broker／result backend 都是 Redis，`REDIS_URL`）
- `tasks.run_agent_task(task_id)`：執行一個父任務（依 Orchestrator 逐階段跑 Agent）
- `runner`：狀態機轉換、事件（先寫 PostgreSQL 再 PUBLISH）、`agent_executions`
- `agent_runtime.DbAgentRuntime`：`jb_one_agents.agents.AgentRuntime` 的資料庫實作

與 apps/api 共用同一個環境與 image（`app.models`、`app.services`）；啟動方式：
`celery -A jb_one_worker.celery_app worker --loglevel=INFO`。
"""
