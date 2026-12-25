"""維運（Phase 7）：資料庫備份紀錄、白名單修復動作、維運設定。

- `backup_runs`：每次備份（排程或手動）一筆。`kind` 目前只有 `postgres`（平台庫 pg_dump，#46）；
  `gitea` 是母單 #43 預留的種類，之後的票才會寫入。
- 狀態：`queued`（手動觸發、等 worker 接手）→ `running` → `succeeded` | `failed`。排程備份由 worker
  直接建成 `running`。失敗另外寫稽核 `ops.backup.failed`；成功只寫這張表。
- `location` 是備份檔在 worker 容器裡的路徑（備份 volume）；保留天數到期的檔案會被刪除，
  紀錄保留（`location` 指向的檔案可能已不存在）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

BACKUP_KINDS = ("postgres", "gitea")
BACKUP_STATUSES = ("queued", "running", "succeeded", "failed")
BACKUP_TRIGGERS = ("scheduled", "manual")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class BackupRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "backup_runs"
    __table_args__ = (
        CheckConstraint(_in("kind", BACKUP_KINDS), name="kind_valid"),
        CheckConstraint(_in("status", BACKUP_STATUSES), name="status_valid"),
        CheckConstraint(_in("trigger", BACKUP_TRIGGERS), name="trigger_valid"),
        CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="size_non_negative"),
    )

    kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="postgres")
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    trigger: Mapped[str] = mapped_column(String(20), nullable=False)
    # 手動觸發的人（排程為 NULL）；使用者不實體刪除，保險起見 SET NULL
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    location: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 成功時：{tables, rows, pruned: [檔名]}；只放摘要，不放資料內容
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(  # 覆寫 TimestampMixin 以加索引（列表排序）
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )


# ---- 白名單修復動作與維運設定（#57）----

REMEDIATION_STATUSES = (
    "running",
    "succeeded",
    "verification_failed",
    "failed",
    "refused",
    "precheck_failed",
)
REMEDIATION_TRIGGERS = ("agent", "user")


class RemediationAction(UUIDPrimaryKeyMixin, Base):
    """一次白名單修復動作（Agent 自動或人工按「執行建議的修復」，走同一條路徑）。

    - `status`：running → succeeded（驗證通過）| verification_failed（執行了但驗證沒過）| failed
      （執行時出錯）；refused（白名單動作停用、或同一目標一小時內超過上限，沒有執行）、
      precheck_failed（前置檢查沒過，沒有執行）。
    - `precheck`／`result`／`verification`：動作前檢查、執行摘要、動作後驗證（只放摘要，不放資料）。
    - `audit_log_id`：這次動作的稽核紀錄（誰觸發、對哪個目標、執行了什麼、結果如何）。
    - 每小時上限依 `target` 與 `started_at` 計算（refused 不算一次）。
    """

    __tablename__ = "remediation_actions"
    __table_args__ = (
        CheckConstraint(_in("status", REMEDIATION_STATUSES), name="status_valid"),
        CheckConstraint(_in("triggered_by", REMEDIATION_TRIGGERS), name="triggered_by_valid"),
        Index("ix_remediation_actions_target_started_at", "target", "started_at"),
        Index("ix_remediation_actions_incident_id_started_at", "incident_id", "started_at"),
    )

    incident_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    action_code: Mapped[str] = mapped_column(String(100), nullable=False)
    target: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    triggered_by: Mapped[str] = mapped_column(String(10), nullable=False)
    triggered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    precheck: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    verification: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 不加 FK：audit_logs 是 append-only（不可 UPDATE／DELETE／TRUNCATE），不被其他表參照
    audit_log_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


class OpsSetting(Base):
    """維運設定（key-value）：`auto_remediation_enabled`、`hourly_limit_default`、`actions`。

    沒有那一列時用程式碼的預設值（環境變數，見 `app/core/ops_config.py`）；只有 IT Admin 在
    `PUT /ops/settings` 改過的值才會寫進來。白名單動作本身固定在程式碼，`actions` 只存各動作的
    啟用與上限 `{code: {enabled, hourly_limit}}`。
    """

    __tablename__ = "ops_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
