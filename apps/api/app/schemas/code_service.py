"""程式碼服務與建置的請求／回應 schema（P4-c #51）。

前端型別在 packages/shared-types/src/code-services.ts。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.project import UserRef

CodeServiceKind = Literal["api", "page"]
CodeServiceStatus = Literal["active", "archived"]
BuildTrigger = Literal["agent", "manual", "merge"]
BuildStatus = Literal["queued", "building", "checking", "passed", "failed"]
# error：工具本身無法執行（例如弱點資料庫過期，P5-c #74），與 failed 一樣擋下建置
CheckStatus = Literal["passed", "failed", "skipped", "error"]

_BRANCH_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$"


class BuildCheckData(BaseModel):
    name: str = Field(
        description="檢查代碼：build、secret_scan、dockerfile_user、ruff、mypy、pytest…；"
        "資安掃描 semgrep、trivy_image、gitleaks（P5-c #74）"
    )
    label: str = Field(description="給人看的名稱")
    status: CheckStatus
    summary: str
    details: list[str] = Field(description="重點錯誤（已遮掉秘密）")
    duration_ms: int


class BuildSummaryData(BaseModel):
    id: uuid.UUID
    service_id: uuid.UUID
    trigger: BuildTrigger
    git_branch: str
    git_commit: str
    pr_number: int | None
    status: BuildStatus
    attempt: int = Field(description="第幾次修正（重試＋1）")
    image_digest: str | None
    duration_ms: int | None
    error_code: str | None
    error_message: str | None
    failed_checks: list[str] = Field(description="未通過的檢查代碼")
    task_id: uuid.UUID | None = Field(description="觸發這次建置的 AI 任務（手動建置為 null）")
    retry_of: uuid.UUID | None
    triggered_by: UserRef | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class BuildData(BuildSummaryData):
    service_name: str
    application_id: uuid.UUID
    checks: list[BuildCheckData]
    has_log: bool
    can_manage: bool = Field(description="能否重試（Project owner 或 applications.manage）")


class CodeServiceData(BaseModel):
    id: uuid.UUID
    application_id: uuid.UUID
    name: str = Field(description="服務名稱，同應用 repo 的子目錄")
    kind: CodeServiceKind
    purpose: str | None
    status: CodeServiceStatus
    current_build: BuildSummaryData | None = Field(description="最近一次觸發的建置")
    can_manage: bool = Field(description="能否觸發建置（Project owner 或 applications.manage）")
    created_at: datetime
    updated_at: datetime


class TriggerBuildRequest(BaseModel):
    branch: str = Field(
        min_length=1, max_length=200, pattern=_BRANCH_PATTERN, description="要建置的分支"
    )

    @field_validator("branch")
    @classmethod
    def _no_dot_segments(cls, value: str) -> str:
        if ".." in value or value.endswith(("/", ".lock")):
            raise ValueError("分支名稱不合法")
        return value


class SyncServicesRequest(BaseModel):
    branch: str = Field(default="main", min_length=1, max_length=200, pattern=_BRANCH_PATTERN)


class BuildLogData(BaseModel):
    build_id: uuid.UUID
    available: bool = Field(description="日誌檔是否存在（還沒開始建置時為 false）")
    content: str = Field(description="日誌內容（已遮掉秘密）；太長時只回結尾")
    size: int = Field(description="日誌檔總位元組")
    truncated: bool


class BuildDiffData(BaseModel):
    build_id: uuid.UUID
    source: Literal["pull_request", "branch"] = Field(
        description="pull_request：PR 的 diff；branch：分支與 main 目前內容的差異"
    )
    pr_number: int | None
    base: str
    head: str = Field(description="分支名稱（PR）或 commit sha（branch）")
    files_changed: int
    diff: str = Field(description="unified diff")
    truncated: bool


class PullRequestCommentRequest(BaseModel):
    """Owner 對 AI 開的 PR 留意見（#53）：同時留言到 Gitea，並轉成該服務 Agent 的修改指令。"""

    body: str = Field(min_length=1, max_length=4000, description="修改意見（純文字或 Markdown）")

    @field_validator("body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("意見不能是空白")
        return value.strip()


class PullRequestCommentData(BaseModel):
    service_id: uuid.UUID
    pr_number: int
    task_id: uuid.UUID = Field(description="重新排入的 AI 任務（父任務）")
    stage: str = Field(
        description="會依意見修改的階段：backend（api 服務）或 frontend（page 服務）"
    )
    revision_id: str
    gitea_comment_id: int
    task_status: str
