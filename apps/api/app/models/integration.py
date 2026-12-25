"""外部連線（P6-d，#61）：自動化流程與 Agent 要連的外部系統。

- `external_connections`：類型、非機密設定（`config`，JSONB）、加密後的憑證
  （`encrypted_credentials`，格式見 `app.services.integration_crypto`）與只顯示末 4 碼的
  `credential_hint`。憑證只能寫入、不能讀出（API 永遠不回傳）。
  `id` 在 Python 端先產生，因為加密時要把它綁進 AAD。
- `external_connection_projects`：允許使用這條連線的 Project。**清單為空＝沒有任何 Project
  可用**。刪除連線是硬刪除（關聯 CASCADE，憑證一併銷毀）。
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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

CONNECTION_TYPES = ("http", "smtp", "teams_webhook", "database")
CONNECTION_STATUSES = ("active", "disabled")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class ExternalConnection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "external_connections"
    __table_args__ = (
        CheckConstraint(_in("type", CONNECTION_TYPES), name="type_valid"),
        CheckConstraint(_in("status", CONNECTION_STATUSES), name="status_valid"),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    type: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    encrypted_credentials: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_hint: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="active", index=True
    )
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_test_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


# 名稱不分大小寫唯一
Index("uq_external_connections_name_lower", func.lower(ExternalConnection.name), unique=True)


class ExternalConnectionProject(Base):
    __tablename__ = "external_connection_projects"

    connection_id: Mapped[uuid.UUID] = mapped_column(
        # 預設名稱超過 PostgreSQL 的 63 字元上限，明確指定
        ForeignKey(
            "external_connections.id",
            ondelete="CASCADE",
            name="fk_ext_conn_projects_connection_id_external_connections",
        ),
        primary_key=True,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
