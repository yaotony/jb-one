"""Maintenance Agent（A12）與執行環境之間的介面（port）。

A12 不屬於任何專案或對話，所以不用 Phase 2 的 `AgentRuntime`（對話、附件、規格文件），改用
這裡的 `MaintenanceRuntime`：

- 模型呼叫（`complete`）一律經 AI Gateway，runtime 負責 Token 預算、取消檢查與用量紀錄
  （沿用 Phase 2 的任務機制：`agent_tasks`／`agent_executions`）。
- **唯讀查詢**：日誌（Loki）、指標（Prometheus）、任務與執行紀錄（只有狀態、錯誤、時間等
  中繼資料，不含對話與需求內容）、部署版本紀錄（Phase 5 前為空）。
- **白名單動作**：`execute_action` 只能執行程式碼裡固定的白名單動作；動作是否存在、是否啟用、
  總開關、每小時上限、前置檢查、驗證、稽核都在 runtime 的另一側（apps/api 的
  `app.services.remediation`）判斷，人工按與 Agent 執行走同一條路徑。

ADR-0004：這個介面**沒有任何資料庫查詢或讀取正式資料的方法**。Agent 想做也做不到——邊界由
介面決定，不是靠 prompt 約束。worker 以 `jb_one_worker.maintenance.runtime.DbMaintenanceRuntime`
實作，測試用 `jb_one_agents.testing.InMemoryMaintenanceRuntime`。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from jb_one_llm import GatewayRequest, GatewayResponse

ActionStatus = Literal[
    "succeeded", "verification_failed", "failed", "refused", "precheck_failed", "running"
]


@dataclass(frozen=True)
class IncidentContext:
    """要診斷的異常紀錄（不含任何正式資料）。"""

    id: uuid.UUID
    rule_code: str
    target: str
    severity: str
    status: str
    source: str
    service: str | None
    application_id: uuid.UUID | None
    title: str
    summary: str | None
    first_seen: datetime
    last_seen: datetime
    occurrence_count: int
    details: dict[str, Any] = field(default_factory=dict)
    note: str | None = None
    """重新診斷時維運人員附的補充資訊。"""
    previous_diagnosis: dict[str, Any] | None = None


@dataclass(frozen=True)
class ActionInfo:
    """白名單動作的說明（給模型看的清單；動作本體在 apps/api）。"""

    code: str
    name: str
    description: str
    target_type: str
    target_hint: str
    enabled: bool
    suggested_target: str | None = None


@dataclass(frozen=True)
class ActionOutcome:
    """`execute_action` 的結果（已寫入 remediation_actions、時間軸與稽核）。"""

    remediation_id: uuid.UUID | None
    action_code: str
    target: str
    status: ActionStatus
    summary: str
    incident_status: str


@dataclass(frozen=True)
class LogLine:
    at: datetime
    service: str
    level: str | None
    line: str


@dataclass(frozen=True)
class MetricPoint:
    labels: dict[str, str]
    value: float


@dataclass(frozen=True)
class TaskExecutionRecord:
    attempt: int
    status: str
    started_at: datetime
    completed_at: datetime | None
    token_input: int
    token_output: int
    last_steps: tuple[str, ...] = ()


@dataclass(frozen=True)
class TaskRecord:
    """任務的中繼資料（不含 input／result 內容、對話或需求文字）。"""

    id: uuid.UUID
    parent_task_id: uuid.UUID | None
    agent_code: str
    task_type: str
    stage: str | None
    status: str
    error_code: str | None
    error_message: str | None
    retry_count: int
    max_retries: int
    timeout_seconds: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    executions: tuple[TaskExecutionRecord, ...] = ()


@dataclass(frozen=True)
class DeploymentRecord:
    id: str
    service: str | None
    application_id: str | None
    version: str
    environment: str
    status: str
    deployed_at: datetime


class SourceUnavailableError(Exception):
    """唯讀資料來源（Loki、Prometheus…）暫時查不到；訊息可以直接給模型與使用者看（不含位址）。"""


class MaintenanceRuntime(Protocol):
    """worker 提供給 Maintenance Agent 的能力（只有這些，沒有別的）。"""

    async def complete(self, request: GatewayRequest, *, step: str) -> GatewayResponse:
        """經 AI Gateway 呼叫模型；runtime 補 model、metadata，檢查預算與取消。"""
        ...

    async def log(self, entry_type: str, **data: Any) -> None:
        """附加一筆執行日誌（`agent_executions.log`）。"""
        ...

    async def load_incident(self) -> IncidentContext: ...

    async def available_actions(self) -> list[ActionInfo]:
        """白名單動作（含是否啟用與這筆異常建議的目標）。"""
        ...

    async def auto_remediation_enabled(self) -> bool:
        """自動修復總開關（`ops_settings`）；關閉時 Agent 只診斷不動手。"""
        ...

    # ---- 唯讀查詢（ADR-0004：沒有資料庫查詢工具）----

    async def query_logs(
        self,
        *,
        service: str,
        contains: str | None,
        level: str | None,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[LogLine]: ...

    async def query_metrics(self, promql: str) -> list[MetricPoint]: ...

    async def query_task_records(
        self, *, task_id: uuid.UUID | None, agent_code: str | None, limit: int
    ) -> list[TaskRecord]: ...

    async def query_deployments(
        self, *, service: str | None, application_id: str | None, limit: int
    ) -> list[DeploymentRecord]: ...

    # ---- 結果與白名單動作 ----

    async def report_diagnosis(self, report: dict[str, Any]) -> None:
        """把診斷寫進異常紀錄（`incidents.diagnosis`）與時間軸。"""
        ...

    async def execute_action(self, code: str, target: str, reason: str) -> ActionOutcome:
        """執行白名單動作（前置檢查→執行→驗證，寫時間軸與稽核）；不在白名單回 refused。"""
        ...
