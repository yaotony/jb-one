"""應用對外 API 金鑰與呼叫紀錄（P6-d2 #67）。

- `app_api_keys`：應用某個環境（`test`／`production`）的 API 金鑰。只存 SHA-256 雜湊（`key_hash`）與
  畫面辨識用的前綴（`key_prefix`）；明文只在建立的回應出現一次。`permissions` 是權限碼清單
  （`<實體>:<動作>`，見 `jb_one_runtime.api_keys.codes`）。撤銷是軟刪除
  （`revoked_at`、`revoked_by`），
  紀錄保留供稽核與呼叫紀錄對照。`created_by` 是建立金鑰的人：金鑰寫入的記錄以他為建立者，他停用
  或被刪除（SET NULL）後金鑰一律 401。`last_used_at` 由 runtime 批次更新。
- `app_api_calls`：每次用金鑰呼叫資料 API 的紀錄（runtime 寫入；能辨識出金鑰的呼叫才記，包括因撤銷、
  過期、錯環境、超過速率被拒絕的）。`application_id`、`environment` 從金鑰複製一份，方便依應用查詢；
  保留 `API_CALL_RETENTION_DAYS` 天（worker 每小時清除）。

runtime 的資料庫權限（migration 0029）：`app_api_keys` 只有查詢需要的欄位 SELECT 與
`last_used_at` 的 UPDATE；`app_api_calls` 只有 INSERT。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

API_KEY_ENVIRONMENTS = ("test", "production")
RATE_LIMIT_MIN = 1
RATE_LIMIT_MAX = 3000


class AppApiKey(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "app_api_keys"
    __table_args__ = (
        CheckConstraint("environment IN ('test', 'production')", name="environment_valid"),
        CheckConstraint(
            f"rate_limit_per_minute BETWEEN {RATE_LIMIT_MIN} AND {RATE_LIMIT_MAX}",
            name="rate_limit_range",
        ),
        CheckConstraint("char_length(key_hash) = 64", name="key_hash_length"),
        Index(
            "ix_app_api_keys_application_env_created", "application_id", "environment", "created_at"
        ),
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    environment: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    permissions: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    rate_limit_per_minute: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("60")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AppApiCall(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "app_api_calls"
    __table_args__ = (
        CheckConstraint("environment IN ('test', 'production')", name="environment_valid"),
        Index(
            "ix_app_api_calls_application_env_occurred",
            "application_id",
            "environment",
            "occurred_at",
        ),
        Index("ix_app_api_calls_key_occurred", "key_id", "occurred_at"),
        Index("ix_app_api_calls_occurred_at", "occurred_at"),
    )

    key_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("app_api_keys.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    environment: Mapped[str] = mapped_column(String(20), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
