"""資安掃描閘門的請求／回應 schema（P5-c #74）。

前端型別在 packages/shared-types/src/security.ts；兩邊欄位必須一致。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.code_service import BuildCheckData, BuildStatus, BuildTrigger
from app.schemas.project import UserRef

SecuritySeverity = Literal["critical", "high", "medium", "low", "unknown"]
SecurityTool = Literal["semgrep", "trivy_image", "gitleaks"]
SecurityThreshold = Literal["critical", "high", "medium", "low"]
SecurityExceptionStatus = Literal["active", "expired", "revoked"]
SecurityScanStatus = Literal["passed", "failed", "error", "not_run"]


class SecurityFindingData(BaseModel):
    id: uuid.UUID
    build_id: uuid.UUID
    application_id: uuid.UUID
    service_id: uuid.UUID
    service_name: str
    tool: SecurityTool
    rule_id: str
    severity: SecuritySeverity
    file: str | None
    line: int | None
    package: str | None
    installed_version: str | None
    fixed_version: str | None
    message: str
    fingerprint: str
    exception_id: uuid.UUID | None = Field(
        description="命中的例外；非 null＝被例外蓋掉（不擋建置）"
    )
    created_at: datetime


class SecuritySettingsData(BaseModel):
    severity_threshold: SecurityThreshold = Field(
        description="達到這個嚴重度以上（且沒有被例外蓋掉）的 finding 擋下建置；unknown 一律不擋"
    )
    updated_by: UserRef | None
    updated_at: datetime
    can_manage: bool = Field(description="目前使用者能否修改（有 security.manage）")


class SecuritySettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity_threshold: SecurityThreshold


class SecurityExceptionData(BaseModel):
    id: uuid.UUID
    application_id: uuid.UUID
    application_code: str
    application_name: str
    tool: SecurityTool
    rule_id: str
    package: str | None
    reason: str
    expires_at: datetime
    created_by: UserRef | None
    created_at: datetime
    revoked_at: datetime | None
    revoked_by: UserRef | None
    status: SecurityExceptionStatus


class SecurityExceptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_id: uuid.UUID
    tool: SecurityTool
    rule_id: str = Field(min_length=1, max_length=200)
    package: str | None = Field(
        default=None, max_length=255, description="只比對這個套件；省略＝這條規則的全部 finding"
    )
    reason: str = Field(min_length=1, max_length=2000, description="為什麼可以放行（必填）")
    expires_at: datetime = Field(description="到期時間：必須在未來，最晚為現在起 90 天")

    @field_validator("rule_id", "reason")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("不可空白")
        return value

    @field_validator("package")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("expires_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("必須包含時區")
        return value


class SecurityScanData(BaseModel):
    """一個程式碼服務最近一次結束的建置的掃描結果（`GET /security/scans`）。"""

    application_id: uuid.UUID
    application_code: str
    application_name: str
    project_id: uuid.UUID
    service_id: uuid.UUID
    service_name: str
    build_id: uuid.UUID
    trigger: BuildTrigger
    build_status: BuildStatus
    finished_at: datetime | None
    checks: list[BuildCheckData] = Field(description="這次建置的掃描項目（沒跑過的不列）")
    scan_status: SecurityScanStatus
    finding_counts: dict[str, int] = Field(description="未被例外蓋掉的 finding 數，依嚴重度")
    excepted_count: int
