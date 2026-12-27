"""QA 執行與測試案例（P5-b1 #75）。

- `qa_runs`：對某個應用版本執行一次 QA（平台依 DSL 自動產生的案例，在每次重建的
  `app_<code>_qa` 執行，不碰試用的 `app_<code>_test`）。`status`：`queued` → `running` →
  `passed`／`failed`；平台問題（runtime 不可用、prepare 失敗、逾時）是 `error`，使用者取消是
  `cancelled`。`triggered_by`：`agent`（任務樹的 `testing` 階段，`task_id`＝那個子任務）或
  `user`（手動，`requested_by`）。`summary`：總數與依類型的 total／passed／failed／error／skipped，
  加上失敗案例的標題（最多 20 筆）。`log_path` 是相對於 `QA_LOG_ROOT` 的完整日誌。
  同一個應用同時只能有一筆 `queued`／`running`（部分唯一索引）。
- `test_cases`：一個版本的測試案例（`source=platform` 由平台產生；`agent` 留給 P5-b2 #140）。
  `fingerprint`＝類型＋目標＋情境的雜湊，同一版本內唯一（重跑時沿用，不重複建立）。
- `test_results`：一次執行裡每個案例的結果（`log_excerpt` 已截斷、遮罩）。

QA 結果寫回 `app_versions.qa_status`（0025 建立）：開始 `running`，結束 `passed`／`failed`；
`error`、`cancelled` 時回到 `not_run`。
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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

QA_RUN_STATUSES = ("queued", "running", "passed", "failed", "cancelled", "error")
QA_RUN_ACTIVE_STATUSES = ("queued", "running")
QA_RUN_TRIGGERS = ("agent", "user")
TEST_CASE_TYPES = ("api", "permission", "workflow", "unit", "e2e")
TEST_CASE_SOURCES = ("platform", "agent")
TEST_RESULT_STATUSES = ("passed", "failed", "error", "skipped")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class QaRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "qa_runs"
    __table_args__ = (
        CheckConstraint(_in("status", QA_RUN_STATUSES), name="status_valid"),
        CheckConstraint(_in("triggered_by", QA_RUN_TRIGGERS), name="triggered_by_valid"),
        Index(
            "uq_qa_runs_application_active",
            "application_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_qa_runs_application_id_created_at", "application_id", "created_at"),
        Index("ix_qa_runs_status_created_at", "status", "created_at"),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    app_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("app_versions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="queued")
    triggered_by: Mapped[str] = mapped_column(String(10), nullable=False)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    summary: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # error／cancelled 的原因（QA_ENVIRONMENT_UNAVAILABLE 等）；訊息是平台產生的人話
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    log_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TestCase(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "test_cases"
    __table_args__ = (
        UniqueConstraint("app_version_id", "fingerprint"),
        CheckConstraint(_in("type", TEST_CASE_TYPES), name="type_valid"),
        CheckConstraint(_in("source", TEST_CASE_SOURCES), name="source_valid"),
    )
    __test__ = False  # 不是 pytest 的測試類別

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    app_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("app_versions.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False, server_default="platform")
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    expected: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


class TestResult(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "test_results"
    __table_args__ = (
        UniqueConstraint("qa_run_id", "test_case_id"),
        CheckConstraint(_in("status", TEST_RESULT_STATUSES), name="status_valid"),
    )
    __test__ = False

    qa_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("qa_runs.id", ondelete="CASCADE"), nullable=False
    )
    test_case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    log_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
