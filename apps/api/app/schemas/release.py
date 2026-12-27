"""發布申請、核准與正式環境回復的請求與回應（P5-e2 #77；ADR-0008）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.application import (
    AppVersionQaStatus,
    AppVersionScanStatus,
    ChangeClass,
    DeploymentData,
)
from app.schemas.project import UserRef

ReleaseStatus = Literal[
    "pending",
    "owner_approved",
    "approved",
    "deploying",
    "deployed",
    "failed",
    "rejected",
    "cancelled",
    "rolled_back",
]
ReleaseStage = Literal["owner", "it_admin"]
ReleaseDecision = Literal["approved", "rejected"]


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("不可空白")
    return stripped


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


# ---- 請求 ----


class ReleaseCreate(BaseModel):
    """申請把一個版本發布到正式環境。"""

    version_id: uuid.UUID
    note: str | None = Field(default=None, max_length=2000, description="申請說明（選填）")

    _note = field_validator("note")(_strip_optional)


class ReleaseApproveRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=2000, description="核准意見（選填）")

    _comment = field_validator("comment")(_strip_optional)


class ReleaseRejectRequest(BaseModel):
    comment: str = Field(min_length=1, max_length=2000, description="退回意見（必填）")

    _comment = field_validator("comment")(_strip_required)


class ProductionRollbackRequest(BaseModel):
    """把正式環境切回曾經部署成功過的版本（Project owner 或 `applications.manage`）。"""

    to_version_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=1000, description="回復原因（必填）")

    _reason = field_validator("reason")(_strip_required)


# ---- 回應 ----


class ReleaseVersionRef(BaseModel):
    id: uuid.UUID
    version: int


class ReleaseApplicationRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    project_id: uuid.UUID


class GateItemData(BaseModel):
    key: str = Field(
        description="project_active／not_in_production／test_version／scan／qa／"
        "service_migrations／secrets"
    )
    label: str
    passed: bool
    message: str
    code: str | None = Field(
        description="不通過時的錯誤碼（SERVICE_MIGRATION_UNSUPPORTED、SECRETS_NOT_CONFIGURED；"
        "其他為 null）"
    )
    fields: list[str] = Field(description="服務名稱或憑證名稱（不含值）")


class SchemaCheckData(BaseModel):
    """runtime 以 environment=production dry-run 的摘要。"""

    status: Literal["applied", "noop", "planned", "rejected"]
    is_rollback: bool
    operations: int = Field(description="要執行的 DDL 數")
    blocked: list[dict[str, Any]] = Field(
        description="會被擋下的變更（entity、field、code、message、suggestion）"
    )
    retained: list[dict[str, Any]] = Field(
        description="DSL 拿掉、正式環境保留不 DROP 的項目（entity、field、message）"
    )


class ServiceChangeData(BaseModel):
    name: str
    status: Literal["added", "removed", "changed", "unchanged"]
    from_image_digest: str | None
    to_image_digest: str | None


class ReleasePreviewData(BaseModel):
    """申請發布前的預覽：變更類型、需要誰核准、閘門結果。"""

    application_id: uuid.UUID
    version: ReleaseVersionRef
    base_version: ReleaseVersionRef | None = Field(description="目前的正式版本；null＝第一次發布")
    change_class: ChangeClass | None = Field(description="資料結構會被擋下時為 null")
    required_stages: list[ReleaseStage]
    owner_auto_approved: bool = Field(
        description="申請者本人是 Project owner：owner 階段在建立時自動通過"
    )
    gates: list[GateItemData]
    gates_passed: bool
    schema_check: SchemaCheckData | None = Field(
        description="正式環境 dry-run；閘門沒通過或 runtime 無法使用時為 null"
    )
    schema_blocked: bool
    services: list[ServiceChangeData]
    in_progress_release_id: uuid.UUID | None = Field(description="同一個應用進行中的申請")
    can_request: bool = Field(description="閘門通過、沒有被擋下、沒有進行中的申請")


class ReleaseApprovalData(BaseModel):
    id: uuid.UUID
    stage: ReleaseStage
    approver: UserRef | None
    decision: ReleaseDecision
    comment: str | None
    auto: bool
    created_at: datetime


class ReleaseData(BaseModel):
    id: uuid.UUID
    application: ReleaseApplicationRef
    version: ReleaseVersionRef
    base_version: ReleaseVersionRef | None
    change_class: ChangeClass
    status: ReleaseStatus
    current_stage: ReleaseStage | None = Field(
        description="等待哪個階段核准（pending＝owner、owner_approved＝it_admin，其他 null）"
    )
    required_stages: list[ReleaseStage]
    requested_by: UserRef | None
    note: str | None
    scan_status: AppVersionScanStatus
    qa_status: AppVersionQaStatus
    deployment_id: uuid.UUID | None
    decided_at: datetime | None
    error_code: str | None
    error_message: str | None
    can_approve: bool = Field(description="目前的使用者可以核准或退回目前的階段")
    can_cancel: bool = Field(description="目前的使用者是申請者，而且還在核准中")
    created_at: datetime
    updated_at: datetime


class VersionCompareLink(BaseModel):
    from_version_id: uuid.UUID
    to_version_id: uuid.UUID
    api_path: str = Field(description="`GET /applications/{id}/versions/compare?from=&to=`")


class ReleaseDetailData(ReleaseData):
    approvals: list[ReleaseApprovalData]
    gate_snapshot: dict[str, Any] = Field(
        description="申請時的閘門結果（gates、test_deployment、schema_check、services）"
    )
    compare: VersionCompareLink | None = Field(description="第一次發布時為 null")
    deployment: DeploymentData | None


class RollbackPreviewData(BaseModel):
    application_id: uuid.UUID
    from_version: ReleaseVersionRef
    to_version: ReleaseVersionRef
    schema_check: SchemaCheckData
    blocked: bool = Field(description="資料結構不相容，回復會被擋下")
    services: list[ServiceChangeData]
