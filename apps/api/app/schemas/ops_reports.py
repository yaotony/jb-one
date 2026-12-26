"""維運報告（#59）的回應與請求格式。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

ReportPeriodType = Literal["weekly", "monthly"]
ReportGenerator = Literal["schedule", "user"]


class ReportHeadline(BaseModel):
    """列表上顯示的幾個關鍵數字（完整 metrics 在詳情）。"""

    availability_percent: float | None
    incident_total: int | None
    cost_twd: float | None
    ai_summary: str | None = Field(description="generated／disabled／skipped／failed")


class OpsReportItem(BaseModel):
    id: uuid.UUID
    period_type: ReportPeriodType
    period_start: datetime
    period_end: datetime = Field(description="不含")
    title: str
    generated_at: datetime
    generated_by: ReportGenerator
    generated_by_user_id: uuid.UUID | None
    headline: ReportHeadline


class OpsReportDetail(OpsReportItem):
    content: str = Field(description="Markdown")
    metrics: dict[str, Any]


class GenerateReportRequest(BaseModel):
    period_type: ReportPeriodType
    period_start: date = Field(description="當地（BACKUP_TIMEZONE）日期，含")
    period_end: date | None = Field(
        default=None,
        description="當地日期，含；省略時 weekly＝起日起 7 天、monthly＝起日所在月的月底",
    )
    ai_summary: bool = Field(
        default=True, description="false＝這次不要 AI 摘要（設定已關閉時填 true 也不會產生）"
    )
