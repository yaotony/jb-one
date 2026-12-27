"""發布申請與核准（P5-e2 #77；ADR-0008）。

- `release_requests`：把一個應用版本發布到正式環境的申請。`base_version_id` 是申請當時的正式版本
  （NULL＝第一次發布），部署前若正式版本已經不是它，申請轉 `failed`（`RELEASE_BASE_CHANGED`）。
  `change_class` 在建立時計算（`dsl_only`／`code`／`destructive`），決定需要幾段核准。
  `gate_snapshot` 記申請時的閘門結果（掃描、QA、測試部署、dry-run）。
  同一個應用同時只能有一筆進行中的申請（`pending`、`owner_approved`、`approved`、`deploying`，
  部分唯一索引）。`deployment_id` 指向發布觸發的正式部署（失敗時是失敗的那一筆）。
- `release_approvals`：每個階段（`owner`／`it_admin`）最多一筆決定（核准或退回）；
  `auto=true` 表示申請者本人就是 Project owner，owner 階段在建立時自動通過。

狀態機見 `app/services/releases.py` 與 docs/RELEASE_PROCESS.md。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

RELEASE_CHANGE_CLASSES = ("dsl_only", "code", "destructive")
RELEASE_STATUSES = (
    "pending",
    "owner_approved",
    "approved",
    "deploying",
    "deployed",
    "failed",
    "rejected",
    "cancelled",
    "rolled_back",
)
# 進行中：同一個應用同時只能有一筆（部分唯一索引）
RELEASE_ACTIVE_STATUSES = ("pending", "owner_approved", "approved", "deploying")
RELEASE_STAGES = ("owner", "it_admin")
RELEASE_DECISIONS = ("approved", "rejected")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class ReleaseRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "release_requests"
    __table_args__ = (
        CheckConstraint(_in("change_class", RELEASE_CHANGE_CLASSES), name="change_class_valid"),
        CheckConstraint(_in("status", RELEASE_STATUSES), name="status_valid"),
        Index(
            "uq_release_requests_application_active",
            "application_id",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'owner_approved', 'approved', 'deploying')"
            ),
        ),
        Index("ix_release_requests_application_id_created_at", "application_id", "created_at"),
        Index("ix_release_requests_status_created_at", "status", "created_at"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    app_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("app_versions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # 申請當時的正式版本；NULL＝第一次發布
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_versions.id", ondelete="RESTRICT"), nullable=True
    )
    change_class: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    requested_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    gate_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    deployment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True
    )
    # 核准流程有結果的時間（最後核准、退回、取消）
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # failed 的原因（RELEASE_BASE_CHANGED、部署的錯誤碼等）；訊息是平台產生的人話，不含使用者輸入
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class ReleaseApproval(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "release_approvals"
    __table_args__ = (
        UniqueConstraint("release_request_id", "stage"),
        CheckConstraint(_in("stage", RELEASE_STAGES), name="stage_valid"),
        CheckConstraint(_in("decision", RELEASE_DECISIONS), name="decision_valid"),
        CheckConstraint("NOT auto OR stage = 'owner'", name="auto_only_owner_stage"),
    )

    release_request_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("release_requests.id", ondelete="CASCADE"), nullable=False
    )
    stage: Mapped[str] = mapped_column(String(20), nullable=False)
    approver_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    auto: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
