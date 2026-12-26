"""程式碼服務與建置紀錄（P4-c #51，ADR-0002）。

- `code_services`：一個服務＝應用 repo 的一個子目錄＝一個 container（`name` 同目錄名稱，
  與 `jb-one.manifest.json` 的服務名稱一致）。`kind` 是 `api` 或 `page`；`status` 是服務本身的狀態
  （`active`／`archived`）；`current_build_id` 指向最近一次觸發的建置
  （列表顯示「最新建置狀態」用）。
- `code_service_builds`：一次建置與品質檢查。
  狀態機 `queued → building → checking → passed | failed`
  （`queued`、`building` 也可以直接 `failed`）。
  `checks` 是每項檢查的結果（`CheckResult.to_dict()` 的陣列）；`attempt` 是第幾次修正（重試＋1）；
  `task_id` 是觸發這次建置的 AI 任務（手動建置為 NULL）；`log_path` 是相對於 `BUILD_LOG_ROOT`
  的日誌檔路徑。`app_versions.services` 與 `deployments` 不在這裡碰（合併與部署是 P4-g）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

CODE_SERVICE_KINDS = ("api", "page")
CODE_SERVICE_STATUSES = ("active", "archived")
BUILD_TRIGGERS = ("agent", "manual", "merge")
BUILD_STATUSES = ("queued", "building", "checking", "passed", "failed")
TERMINAL_BUILD_STATUSES = frozenset({"passed", "failed"})
# 與 jb_one_codegen 的服務名稱規則相同（小寫英文開頭，2～32 字）
SERVICE_NAME_PATTERN = "^[a-z][a-z0-9_]{1,31}$"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class CodeService(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "code_services"
    __table_args__ = (
        UniqueConstraint("application_id", "name"),
        CheckConstraint(_in("kind", CODE_SERVICE_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", CODE_SERVICE_STATUSES), name="status_valid"),
        CheckConstraint(f"name ~ '{SERVICE_NAME_PATTERN}'", name="name_format"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    purpose: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    current_build_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("code_service_builds.id", ondelete="SET NULL", use_alter=True), nullable=True
    )


class CodeServiceBuild(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "code_service_builds"
    __table_args__ = (
        CheckConstraint(_in("trigger", BUILD_TRIGGERS), name="trigger_valid"),
        CheckConstraint(_in("status", BUILD_STATUSES), name="status_valid"),
        CheckConstraint("attempt > 0", name="attempt_positive"),
        CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="duration_non_negative"),
        CheckConstraint("pr_number IS NULL OR pr_number > 0", name="pr_number_positive"),
        Index("ix_code_service_builds_service_id_created_at", "service_id", "created_at"),
        Index("ix_code_service_builds_status_created_at", "status", "created_at"),
    )

    service_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("code_services.id", ondelete="CASCADE"), nullable=False
    )
    trigger: Mapped[str] = mapped_column(String(20), nullable=False)
    git_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    git_commit: Mapped[str] = mapped_column(String(64), nullable=False)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    checks: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    image_digest: Mapped[str | None] = mapped_column(String(128), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    log_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 失敗原因（給人看；Sandbox 本身的問題 error_code 為 SANDBOX_UNAVAILABLE，不是服務程式碼的錯）
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    triggered_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    retry_of: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("code_service_builds.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
