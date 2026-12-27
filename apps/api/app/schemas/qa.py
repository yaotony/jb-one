"""QA 執行與測試案例的 API schema（P5-b1 #75）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

QaRunStatus = Literal["queued", "running", "passed", "failed", "cancelled", "error"]
QaCaseType = Literal["api", "permission", "workflow", "unit", "e2e"]
QaResultStatus = Literal["passed", "failed", "error", "skipped"]


class QaRunCreate(BaseModel):
    version_id: uuid.UUID | None = Field(
        default=None, description="要測試的版本；省略＝目前的測試版本（test_version_id）"
    )


class QaApplicationRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    project_id: uuid.UUID


class QaUserRef(BaseModel):
    id: uuid.UUID
    username: str


class QaRunData(BaseModel):
    id: uuid.UUID
    application: QaApplicationRef
    app_version_id: uuid.UUID
    version: int
    task_id: uuid.UUID | None
    status: QaRunStatus
    triggered_by: Literal["agent", "user"]
    requested_by: QaUserRef | None
    summary: dict[str, Any] = Field(
        description="total／passed／failed／error／skipped，by_type（各類型同樣的數字），"
        "failed_cases（失敗的案例標題與類型，最多 20 筆）"
    )
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    can_cancel: bool = Field(description="進行中，而且目前的使用者可以觸發 QA")
    can_run: bool = Field(description="目前的使用者可以觸發（重新執行）這個應用的 QA")


class QaTestCaseRef(BaseModel):
    id: uuid.UUID
    type: QaCaseType
    source: Literal["platform", "agent"]
    title: str
    fingerprint: str


class QaResultData(BaseModel):
    id: uuid.UUID
    test_case: QaTestCaseRef
    status: QaResultStatus
    duration_ms: int | None
    message: str | None
    log_excerpt: str | None = Field(description="失敗步驟的請求與回應（已截斷、遮罩）")
    created_at: datetime


class QaRunDetailData(QaRunData):
    results: list[QaResultData]


class QaRunLogData(BaseModel):
    qa_run_id: uuid.UUID
    available: bool = Field(description="日誌檔是否存在（還沒開始執行時為 false）")
    content: str = Field(description="日誌內容（已遮掉秘密）；太長時只回結尾")
    size: int
    truncated: bool


class TestCaseData(BaseModel):
    __test__ = False

    id: uuid.UUID
    app_version_id: uuid.UUID
    type: QaCaseType
    source: Literal["platform", "agent"]
    title: str
    steps: list[dict[str, Any]]
    expected: dict[str, Any]
    fingerprint: str
    created_at: datetime


class QaPassRate(BaseModel):
    application: QaApplicationRef
    total: int = Field(description="最近 30 天已完成（passed／failed）的執行數")
    passed: int
    rate: float | None = Field(description="passed／total（0～1）；沒有已完成的執行為 null")
