"""Architect Agent（A03）。

同一個模組放 A03 的多個子圖，每個子圖一個子套件、各自註冊成一個階段（`agents/registry.py`）：

- `contract/`（#52）：階段 key `architecture`，產出服務合約（`specifications` 的
  `service_contract`）。
- 預留 `dsl/`（#86）：階段 key 由 #86 決定（例如 `app_skeleton`），產出 Application DSL 的
  app、menu、roles 片段。

兩個子圖共用 Agent 代碼與 `agents` 表的執行設定（模型、預算、逾時、重試），但 prompt、工具、
輸出 schema 與 LangGraph 圖各自獨立，互不 import；任務樹上是兩個不同的階段子任務。
"""

from jb_one_agents.agents.architect.contract import (
    STEP_LABELS as CONTRACT_STEP_LABELS,
)
from jb_one_agents.agents.architect.contract import (
    WAITING_REASON as CONTRACT_WAITING_REASON,
)
from jb_one_agents.agents.architect.contract import run_contract_agent

ARCHITECT_AGENT_CODE = "A03"

__all__ = [
    "ARCHITECT_AGENT_CODE",
    "CONTRACT_STEP_LABELS",
    "CONTRACT_WAITING_REASON",
    "run_contract_agent",
]
