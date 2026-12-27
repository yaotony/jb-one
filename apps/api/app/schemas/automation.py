"""自動化流程（P6-b，#62）的請求、回應 schema。

前端 `packages/shared-types/src/automation.ts` 與此對齊。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

FlowStatus = Literal["draft", "active", "disabled"]
FlowSource = Literal["manual", "agent"]
RunStatus = Literal["queued", "running", "succeeded", "failed"]
ReportStatus = Literal["running", "succeeded", "failed"]


def _strip_required(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("不可只有空白")
    return value


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


class ProjectRef(BaseModel):
    id: uuid.UUID
    name: str


class CreatorRef(BaseModel):
    id: uuid.UUID
    username: str


class LastRun(BaseModel):
    id: uuid.UUID
    status: RunStatus
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class AgentManualInput(BaseModel):
    item: str
    reason: str | None = None


class AgentFlowConnection(BaseModel):
    key: str
    type: Literal["smtp", "teams_webhook", "http"]
    purpose: str


class AgentFlowInfo(BaseModel):
    """Workflow Agent 產生的流程（P6-g2 #72）：摘要、需要的外部連線、需人工提供的項目。"""

    key: str
    summary: str
    manual_inputs: list[AgentManualInput]
    connections: list[AgentFlowConnection]


class FlowData(BaseModel):
    id: uuid.UUID
    project: ProjectRef
    name: str
    description: str | None
    trigger_event_type: str
    cron: str | None
    status: FlowStatus
    source: FlowSource
    current_version: int
    active_version: int | None = Field(description="推送到 n8n、目前在跑的版本；未啟用過為 null")
    n8n_workflow_id: str | None
    next_run_at: datetime | None = Field(description="排程型流程的下次觸發時間（UTC）")
    last_run: LastRun | None
    can_manage: bool = Field(description="目前使用者能否管理這條流程")
    created_by: CreatorRef | None
    activated_at: datetime | None
    created_at: datetime
    updated_at: datetime
    source_task_id: uuid.UUID | None = Field(
        default=None, description="AI 產生的流程：產生它（最新一版）的生成任務"
    )
    agent: AgentFlowInfo | None = Field(default=None, description="只有 source=agent 才有")


class FlowConfirm(BaseModel):
    """確認啟用 AI 產生的流程（P6-g2 #72）：連線 key → 外部連線 ID（只有一個可用連線時可省略）。"""

    connections: dict[str, uuid.UUID] = Field(default_factory=dict)


class FlowCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    trigger_event_type: str = Field(min_length=1, max_length=100)
    cron: str | None = Field(default=None, max_length=100)
    definition: Any = Field(description="n8n workflow JSON（nodes、connections、settings）")
    note: str | None = Field(default=None, max_length=500)

    _name = field_validator("name")(_strip_required)
    _optional = field_validator("description", "cron", "note")(_strip_optional)


class FlowUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    trigger_event_type: str | None = Field(default=None, min_length=1, max_length=100)
    cron: str | None = Field(default=None, max_length=100)

    _optional = field_validator("description", "cron")(_strip_optional)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value)


class VersionCreate(BaseModel):
    definition: Any
    note: str | None = Field(default=None, max_length=500)

    _note = field_validator("note")(_strip_optional)


class VersionData(BaseModel):
    id: uuid.UUID
    flow_id: uuid.UUID
    version: int
    node_types: list[str]
    node_count: int
    note: str | None
    created_by: CreatorRef | None
    created_at: datetime


class VersionDetail(VersionData):
    definition: dict[str, Any]


class RunData(BaseModel):
    id: uuid.UUID
    flow_id: uuid.UUID
    flow_version: int | None
    event_id: uuid.UUID | None
    event_type: str | None = Field(description="觸發這次執行的事件型別（事件已清掉時為 null）")
    n8n_execution_id: str | None
    status: RunStatus
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    rerun_of: uuid.UUID | None
    created_at: datetime


class RunReport(BaseModel):
    """n8n 回報執行結果（`POST /automation/runs/report`，HMAC 簽章）。"""

    flow_id: uuid.UUID
    event_id: uuid.UUID | None = None
    n8n_execution_id: str | None = Field(default=None, min_length=1, max_length=64)
    status: ReportStatus
    error: str | None = Field(default=None, max_length=4000)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class RunReportResult(BaseModel):
    run_id: uuid.UUID
    status: RunStatus


class CatalogEventType(BaseModel):
    code: str
    label: str


class AutomationCatalog(BaseModel):
    event_types: list[CatalogEventType]
    allowed_node_types: list[str]
    trigger_node_types: list[str]
    schedule_timezone: str


class DisableAllFailure(BaseModel):
    flow_id: uuid.UUID
    message: str


class DisableAllResult(BaseModel):
    disabled_count: int
    flow_ids: list[uuid.UUID]
    n8n_failed: list[DisableAllFailure]
