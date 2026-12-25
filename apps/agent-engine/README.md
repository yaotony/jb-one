# apps/agent-engine（`jb-one-agents`）

AI Agent 執行引擎：每個 Agent 的 prompt、工具與 LangGraph 流程都定義在這裡的程式碼（ADR-0005），
模型呼叫一律經 AI Gateway（`integrations/llm`，ADR-0004）。apps/api 以 path dependency 安裝，
worker（`apps/worker`）在同一個環境裡執行。

| 模組 | 內容 |
|---|---|
| `orchestrator/` | A01：階段定義（`STAGES`，此票只有需求分析 implemented）、`plan_generation()` 建任務樹、`next_runnable()`、`aggregate_status()`、狀態轉換規則 `TRANSITIONS` |
| `agents/base.py` | Agent 與執行環境之間的介面 `AgentRuntime`（worker 以資料庫實作）、`AgentError`（人話原因） |
| `agents/requirement/` | A02 Requirement Agent：system prompt、`submit_requirements` 輸出 schema、LangGraph 圖（context → vision → generate → documents） |
| `agents/maintenance/` | A12 Maintenance Agent（#57）：`MaintenanceRuntime` 介面（只有唯讀查詢與白名單動作，沒有資料庫查詢）、system prompt、`submit_diagnosis` 輸出 schema、LangGraph 圖（context → collect → diagnose → report → remediate） |
| `agents/registry.py` | 階段 → Agent 的註冊表；`MAINTENANCE_AGENT`（A12，不在任務樹上） |
| `tools/` | 工具註冊表 `TOOLS`（每個工具宣告分類）與 `AGENT_TOOLS`；A02 的 `read_attachment_text`、`write_document`；A12 的唯讀查詢 `query_logs`、`query_metrics`、`query_task_records`、`query_deployments`（`tools/ops.py`）與 `execute_remediation` |
| `version.py` | `engine_version()`：環境變數 `ENGINE_VERSION`（image build 時寫入），沒有就 `git rev-parse HEAD` |
| `testing.py` | `InMemoryAgentRuntime`、`sample_requirements()`；A12 用 `InMemoryMaintenanceRuntime`、`sample_diagnosis()`：不需要資料庫的測試 |

## 測試

```bash
cd apps/api
uv run pytest ../agent-engine/tests        # 純單元測試（假 Provider，不需要服務）
uv run ruff check ../agent-engine && uv run mypy ../agent-engine
```

修改 prompt 或流程要走 PR；`agent_executions.engine_version` 記錄執行當下的 commit。
