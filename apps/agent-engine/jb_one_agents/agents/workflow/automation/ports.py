"""A08 自動化流程（P6-g2 #72）與 worker 之間的介面。

worker 的實作是 `jb_one_worker.automation_runtime.DbAutomationRuntime`；寫入 `automation_flows`
的規則（草稿、新版本、不啟用、不同步 n8n）在 `app.services.automation_drafts.save_agent_drafts`。
Agent 拿不到任何應用資料列：輸入只有需求文件、應用 DSL（定義）與 Agent 先前產生的流程規格。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from jb_one_agents.agents.base import AgentRuntime, ContextDocument

FlowChange = Literal["created", "updated", "unchanged"]


@dataclass(frozen=True)
class ExistingAgentFlow:
    """這個專案先前由 Agent 產生的流程（`automation_flows.source='agent'`）。"""

    id: uuid.UUID
    key: str
    name: str
    status: str
    current_version: int
    active_version: int | None
    # 上一次 Agent 交的流程規格（`FlowSpec` 的 dict），修改時給模型看、也用來說明差異
    spec: dict[str, Any] | None


@dataclass(frozen=True)
class AutomationInputs:
    """自動化流程階段的輸入（worker 唯讀提供）。

    - `dsl`、`app_version`：這次 `app_release` 部署的版本（沒有就用應用目前的測試版本）
    - `event_types`：平台登記的事件型別（代碼、名稱），觸發只能用這些
    - `existing_flows`：Agent 先前在這個專案產生的流程（修改時沿用 key 產新版本）
    - `latest_request`：本對話最新一則使用者訊息（修改指令，例如「逾期三天再提醒一次」）
    """

    app_code: str
    app_name: str
    project_summary: str | None
    documents: tuple[ContextDocument, ...]
    structured: dict[str, Any] | None
    dsl: dict[str, Any]
    app_version: int | None
    event_types: tuple[tuple[str, str], ...]
    existing_flows: tuple[ExistingAgentFlow, ...] = ()
    latest_request: str | None = None

    def event_label(self, code: str) -> str:
        return dict(self.event_types).get(code, code)


@dataclass(frozen=True)
class FlowDraft:
    """要寫進 `automation_flows` 的一條草稿（定義已編譯成 n8n workflow JSON 的子集）。"""

    key: str
    name: str
    description: str
    trigger_event_type: str
    cron: str | None
    definition: dict[str, Any]
    spec: dict[str, Any]
    note: str


@dataclass(frozen=True)
class SavedFlow:
    """寫入結果。`change`：新建（v1）、新版本、或內容沒變（不產新版本）。

    `trigger_kept`：流程啟用中，這次的觸發條件（事件型別或 cron）與現在不同；平台沒有套用
    （避免已在 n8n 執行的舊版本收到別種事件），要停用後在流程頁修改。
    """

    id: uuid.UUID
    key: str
    name: str
    version: int
    change: FlowChange
    status: str
    trigger_kept: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


class AutomationRuntime(AgentRuntime, Protocol):
    async def load_automation_inputs(self) -> AutomationInputs: ...

    async def save_flow_drafts(self, drafts: Sequence[FlowDraft]) -> list[SavedFlow]:
        """在同一個交易寫入全部草稿（新流程 draft v1；同 key 的既有流程產新版本），不啟用、
        不同步 n8n。定義沒通過平台驗證時丟 `AgentError("AI_AUTOMATION_INVALID")`。"""
        ...
