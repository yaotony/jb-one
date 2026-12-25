"""維運（Phase 7）：資料庫備份紀錄。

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

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, Text, func, text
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
