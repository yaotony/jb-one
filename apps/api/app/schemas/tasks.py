"""AI 任務、SSE ticket、規格文件的請求與回應 schema（#27）。

前端型別：packages/shared-types/src/tasks.ts。

金額（cost_twd）以 NT$ 浮點數回傳（小數 4 位，只用於顯示）；資料庫存 NUMERIC。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from app.schemas.conversation import MAX_ATTACHMENTS_PER_MESSAGE, MAX_MESSAGE_LENGTH, MessageData

TaskStatus = Literal[
    "queued",
    "running",
    "waiting_user",
    "succeeded",
    "failed",
    "cancelled",
    "handed_over",
    "not_implemented",
    "skipped",
]
DocumentType = Literal[
    "prd",
    "srs",
    "user_stories",
    "acceptance_criteria",
    "business_rules",
    "structured",
    "service_contract",
]
SpecificationStatus = Literal["draft", "confirmed", "superseded"]


class GenerateRequest(BaseModel):
    project_id: uuid.UUID
    conversation_id: uuid.UUID | None = Field(
        default=None, description="沒有給就以需求開頭建立一段新對話"
    )
    request: str = Field(min_length=1, max_length=MAX_MESSAGE_LENGTH, description="一句話需求")
    attachment_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=MAX_ATTACHMENTS_PER_MESSAGE
    )

    @model_validator(mode="after")
    def _clean(self) -> Self:
        self.request = self.request.strip()
        if not self.request:
            raise ValueError("需求內容不可只有空白")
        if len(set(self.attachment_ids)) != len(self.attachment_ids):
            raise ValueError("附件不可重複")
        return self


class TaskError(BaseModel):
    code: str = Field(
        description="原因代碼（budget_exceeded、timeout、provider_unavailable、provider_error、"
        "attachment_parse_failed、monthly_budget_exceeded、agent_error、queue_unavailable）"
    )
    message: str = Field(description="給使用者看的原因")
    stage: str | None = None
    suggestion: str | None = Field(default=None, description="下一步建議")
    detail_code: str | None = Field(default=None, description="原始錯誤代碼（追查用）")


class TaskUsage(BaseModel):
    input_tokens: int
    output_tokens: int
    cost_twd: float


class TaskData(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID | None = Field(
        description="所屬專案；Maintenance Agent 的診斷任務（task_type=diagnose）為 null"
    )
    conversation_id: uuid.UUID | None
    parent_task_id: uuid.UUID | None
    agent_code: str
    task_type: str
    stage: str | None = Field(description="子任務的階段代碼（requirement、architecture…）")
    name: str
    order_index: int
    implemented: bool
    status: TaskStatus
    error: TaskError | None
    result: dict[str, Any] | None
    budget_tokens: int
    timeout_seconds: int
    max_retries: int
    retry_count: int
    cancel_requested: bool
    created_by: uuid.UUID | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    usage: TaskUsage = Field(description="本任務（父任務含全部子任務）累計 Token 與成本")
    children: list[TaskData] = Field(default_factory=list)
    last_event_id: int | None = Field(
        default=None, description="父任務最新事件 id；訂閱 SSE 時當 Last-Event-ID 可接續"
    )


class GenerateResult(BaseModel):
    task_id: uuid.UUID
    conversation_id: uuid.UUID
    message: MessageData = Field(description="這次需求的使用者訊息（已寫入對話）")
    estimated_steps: int = Field(description="預計執行的步驟數（已實作階段的流程節點合計）")
    task: TaskData


class KnowledgeLogHit(BaseModel):
    """Agent 這次執行檢索到的一份知識文件（取自執行日誌的 `knowledge_search` 紀錄，#64）。"""

    document_id: str
    chunk_id: str
    title: str
    score: float = Field(description="相似度（0～1）；同一份文件多個段落命中時取最高分")


class ExecutionData(BaseModel):
    id: uuid.UUID
    task_id: uuid.UUID
    stage: str | None
    agent_code: str
    attempt: int
    model_name: str | None
    token_input: int
    token_output: int
    cost_twd: float
    engine_version: str
    status: str
    log: list[dict[str, Any]]
    knowledge: list[KnowledgeLogHit] = Field(
        default_factory=list,
        description="這次執行檢索到的知識文件（ID、標題、分數；不含段落全文），由已遮罩的日誌整理而來",
    )
    started_at: datetime
    completed_at: datetime | None


class TaskListItem(BaseModel):
    """管理者任務列表的一列（父任務；Token、成本由所有階段的 executions 彙總）。"""

    id: uuid.UUID
    project_id: uuid.UUID | None = Field(description="診斷任務（A12）沒有專案，為 null")
    project_name: str | None
    incident_id: uuid.UUID | None = Field(
        default=None, description="A12 診斷任務對應的異常紀錄（/ops/incidents/{id}）"
    )
    task_type: str = "generate"
    created_by: uuid.UUID | None
    creator_username: str | None
    creator_employee_no: str | None
    agent_code: str = Field(description="父任務的 Agent（Orchestrator）")
    current_agent_code: str | None = Field(
        description="目前（或最後）執行的階段 Agent；沒有可執行階段時為 null"
    )
    current_stage: str | None = Field(description="目前（或最後）階段的代碼")
    current_stage_name: str | None = None
    name: str
    status: TaskStatus
    error: TaskError | None
    cancel_requested: bool
    retry_count: int
    max_retries: int
    queue_position: int | None = Field(description="排隊中時第幾位，否則 null")
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    input_tokens: int
    output_tokens: int
    cost_twd: float


class TicketRequest(BaseModel):
    project_id: uuid.UUID


class TicketData(BaseModel):
    ticket: str = Field(description="放在 SSE 網址的 ?ticket=；一次性")
    expires_in: int = Field(description="秒")


class SpecificationItem(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    conversation_id: uuid.UUID | None
    source_task_id: uuid.UUID | None
    document_type: DocumentType
    filename: str
    version: int
    status: SpecificationStatus = Field(
        description=(
            "draft 草稿；confirmed 已確認（同專案同類型只有一份）；superseded 已被新確認版取代"
        )
    )
    supersedes_id: uuid.UUID | None = Field(
        default=None, description="同對話同類型的上一版（修改指令產生的新版本）"
    )
    confirmed_at: datetime | None = None
    confirmed_by: uuid.UUID | None = None
    created_at: datetime


class SpecificationData(SpecificationItem):
    content: str | None = Field(description="Markdown（structured 類型為 null）")
    structured: dict[str, Any] | None = Field(description="結構化 JSON（只有 structured 類型）")


class ProjectContextData(BaseModel):
    """AI 記得的專案摘要（#28）。還沒有摘要時 summary 為空字串、updated_at 為 null。"""

    project_id: uuid.UUID
    summary: str
    token_estimate: int = Field(description="摘要的 token 估計")
    source_task_id: uuid.UUID | None = Field(
        description="最後一次更新摘要的任務；手動重新整理為 null"
    )
    updated_at: datetime | None
    max_tokens: int = Field(description="進模型前上下文的 token 上限")
    max_messages: int = Field(description="每次帶入本對話最近幾則訊息")
    summary_max_tokens: int = Field(description="摘要的 token 上限")
    documents: list[SpecificationItem] = Field(
        default_factory=list, description="組裝上下文時帶入的文件：各類型已確認版，沒有就最新版"
    )
