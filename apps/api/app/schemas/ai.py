"""AI Agent 中心（模型管理、Agent 列表）的回應 schema。前端型別：packages/shared-types/src/ai.ts。

金額以 NT$ 的浮點數回傳（四捨五入到小數 4 位）：只用於顯示，資料庫存 NUMERIC。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AiUsageData(BaseModel):
    month: str = Field(description="UTC 月份，例如 2026-12")
    calls: int
    input_tokens: int
    output_tokens: int
    cost_twd: float
    budget_twd: float
    budget_percent: float = Field(description="cost / budget × 100，小數 1 位；可能超過 100")
    unpriced_calls: int = Field(description="缺價格、成本未計入的成功呼叫數")


class AiStageUsageItem(BaseModel):
    stage: str = Field(description="llm_calls.metadata.stage；沒有 stage 的呼叫不列入")
    calls: int
    input_tokens: int
    output_tokens: int
    cost_twd: float


class AiStageUsageData(BaseModel):
    month: str = Field(description="UTC 月份，例如 2026-12")
    stages: list[AiStageUsageItem] = Field(description="依成本由大到小")


class ProviderItem(BaseModel):
    name: str
    label: str
    implemented: bool = Field(description="false：只預留介面（ADR-0014）")
    configured: bool = Field(description="是否已設定 API key（不回傳 key 本身）")
    default_model: str | None
    circuit_open: bool
    circuit_retry_after_seconds: int


class ProviderTestResult(BaseModel):
    provider: str
    model: str
    reply: str = Field(description="回應摘要（最多 200 字）")
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_twd: float | None
    call_id: uuid.UUID


AgentStatus = Literal["enabled", "disabled"]


class AgentItem(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    agent_type: str
    model_provider: str
    model_name: str
    token_budget: int
    timeout_seconds: int
    max_retries: int
    status: AgentStatus
    implemented: bool
    platform_logic: bool = Field(
        default=False,
        description="平台邏輯、不呼叫模型（ADR-0005；P5-c #74 起）：模型、預算、逾時、重試不適用",
    )
    description: str = Field(description="這個 Agent 負責的工作（程式碼目錄的說明）")
    calls_7d: int = Field(description="最近 7 日的模型呼叫次數（llm_calls，依 agent_code 彙總）")
    cost_7d_twd: float = Field(description="最近 7 日成本 NT$（缺價格的呼叫不計入）")
    updated_at: datetime


class AgentUpdate(BaseModel):
    """`PATCH /agents/{id}`：只能改執行設定；prompt 與工具在程式碼裡（ADR-0005）。"""

    model_config = ConfigDict(extra="forbid")

    model_name: str | None = Field(default=None, min_length=1, max_length=100)
    token_budget: int | None = Field(default=None, gt=0, le=10_000_000)
    timeout_seconds: int | None = Field(default=None, gt=0, le=3600)
    max_retries: int | None = Field(default=None, ge=0, le=10)
