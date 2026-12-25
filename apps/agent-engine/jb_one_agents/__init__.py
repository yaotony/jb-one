"""AI Agent 執行引擎（ADR-0005）：Orchestrator 與各 Agent 的 prompt、工具、LangGraph 流程。

- `orchestrator`：任務樹（全部階段）、下一個可執行的階段、父任務狀態彙總
- `agents`：Agent 介面（`AgentRuntime` port）與已實作的 Agent（此票只有 A02 Requirement）
- `tools`：Agent 的內部工具（讀附件文字、寫文件）
- `engine_version()`：執行當下的 git commit（寫進 `agent_executions.engine_version`）

模型呼叫一律經 AI Gateway（`jb_one_llm`）；資料庫與事件推播由 apps/worker 實作 runtime。
"""

from jb_one_agents.version import engine_version

__all__ = ["engine_version"]
