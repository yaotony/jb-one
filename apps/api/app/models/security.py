"""程式碼服務的資安掃描閘門（P5-c #74）：findings、例外、門檻設定。

- `security_findings`：每次建置的三項掃描（semgrep、trivy_image、gitleaks）轉成統一格式的發現；
  命中例外的 finding 照樣寫入，`exception_id` 指向那筆例外
  （例外只會撤銷、不會刪除；FK 仍設 SET NULL）。
- `security_exceptions`：以「應用＋工具＋規則 ID（＋套件，可省略）」比對；理由與到期日必填，
  到期日最晚為建立後 90 天（CHECK）。撤銷只寫 `revoked_at`／`revoked_by`，不實際刪除。
- `security_settings`：單列（`id` 固定 1）的門檻 `severity_threshold`（預設 high）。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

SECURITY_TOOLS = ("semgrep", "trivy_image", "gitleaks")
SECURITY_SEVERITIES = ("critical", "high", "medium", "low", "unknown")
# 門檻不能設成 unknown（unknown 一律不擋）
SECURITY_THRESHOLDS = ("critical", "high", "medium", "low")
DEFAULT_SEVERITY_THRESHOLD = "high"
EXCEPTION_MAX_DAYS = 90


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class SecurityException(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "security_exceptions"
    __table_args__ = (
        CheckConstraint(_in("tool", SECURITY_TOOLS), name="tool_valid"),
        CheckConstraint("length(btrim(reason)) > 0", name="reason_required"),
        CheckConstraint(
            f"expires_at > created_at AND expires_at <= created_at + interval "
            f"'{EXCEPTION_MAX_DAYS} days'",
            name="expires_within_90_days",
        ),
        Index(
            "ix_security_exceptions_application_id_tool_rule_id",
            "application_id",
            "tool",
            "rule_id",
        ),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    tool: Mapped[str] = mapped_column(String(20), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(200), nullable=False)
    package: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class SecurityFinding(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "security_findings"
    __table_args__ = (
        CheckConstraint(_in("tool", SECURITY_TOOLS), name="tool_valid"),
        CheckConstraint(_in("severity", SECURITY_SEVERITIES), name="severity_valid"),
        CheckConstraint("line IS NULL OR line > 0", name="line_positive"),
        Index("ix_security_findings_build_id", "build_id"),
        Index("ix_security_findings_tool_rule_id", "tool", "rule_id"),
    )

    build_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("code_service_builds.id", ondelete="CASCADE"), nullable=False
    )
    tool: Mapped[str] = mapped_column(String(20), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(200), nullable=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False)
    file: Mapped[str | None] = mapped_column(String(500), nullable=True)
    line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    package: Mapped[str | None] = mapped_column(String(255), nullable=True)
    installed_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    fixed_version: Mapped[str | None] = mapped_column(String(255), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    exception_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("security_exceptions.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SecuritySetting(Base):
    """單列設定（`id` 固定 1）；migration 寫入預設門檻 high。"""

    __tablename__ = "security_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint(_in("severity_threshold", SECURITY_THRESHOLDS), name="threshold_valid"),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger, primary_key=True, autoincrement=False, server_default=text("1")
    )
    severity_threshold: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default=DEFAULT_SEVERITY_THRESHOLD
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
