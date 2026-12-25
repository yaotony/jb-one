# apps/agent-engine（`jb-one-agents`）

AI Agent 執行引擎：每個 Agent 的 prompt、工具與 LangGraph 流程都定義在這裡的程式碼（ADR-0005），
模型呼叫一律經 AI Gateway（`integrations/llm`，ADR-0004）。apps/api 以 path dependency 安裝，
worker（`apps/worker`）在同一個環境裡執行。

| 模組 | 內容 |
|---|---|
| `orchestrator/` | A01：階段定義（`STAGES`，此票只有需求分析 implemented）、`plan_generation()` 建任務樹、`next_runnable()`、`aggregate_status()`、狀態轉換規則 `TRANSITIONS` |
| `agents/base.py` | Agent 與執行環境之間的介面 `AgentRuntime`（worker 以資料庫實作）、`AgentError`（人話原因） |
| `agents/requirement/` | A02 Requirement Agent：system prompt、`submit_requirements` 輸出 schema、LangGraph 圖（context → vision → generate → documents） |
| `agents/registry.py` | 階段 → Agent 的註冊表 |
| `tools/` | 內部工具：`read_attachment_text`（圖片經 Gateway 視覺辨識＋遮罩）、`write_document` |
| `version.py` | `engine_version()`：環境變數 `ENGINE_VERSION`（image build 時寫入），沒有就 `git rev-parse HEAD` |
| `testing.py` | `InMemoryAgentRuntime`、`sample_requirements()`：不需要資料庫的測試 |

## 測試

```bash
cd apps/api
uv run pytest ../agent-engine/tests        # 純單元測試（假 Provider，不需要服務）
uv run ruff check ../agent-engine && uv run mypy ../agent-engine
```

修改 prompt 或流程要走 PR；`agent_executions.engine_version` 記錄執行當下的 commit。
