"""知識庫（P6-f，#70；規格書 5.2 G）。

- `knowledge_documents`：一份公司文件（部門或全公司、資料分級、狀態、版本、處理狀態、命中統計）。
  `department_id` NULL＝全公司；`cloud_allowed` 是建立或分級變更時依
  `KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS` 算出的快照（False 時不產生向量、不可被 AI 使用）。
  `version` 是最新上傳的版本；`indexed_version` 是目前可被檢索的段落版本（新版處理期間仍用舊版，
  新版 ready 後同一個交易換版並刪舊段落；NULL＝沒有可檢索的段落）。
- `knowledge_chunks`：切段後的文字與向量（pgvector）。維度由 migration 依
  `AI_EMBEDDING_DIMENSIONS` 建立；ORM 不寫死維度，寫入前由 Gateway 保證維度一致。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

KNOWLEDGE_CLASSIFICATIONS = ("public", "internal", "confidential")
KNOWLEDGE_STATUSES = ("active", "disabled", "deleted")
KNOWLEDGE_PROCESSING_STATUSES = ("pending", "processing", "ready", "failed")


def vector_literal(values: list[float]) -> str:
    """pgvector 的文字格式 `[0.1,0.2,...]`（asyncpg 以文字格式傳送 vector 參數）。"""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def parse_vector(value: str) -> list[float]:
    body = value.strip().removeprefix("[").removesuffix("]")
    return [float(item) for item in body.split(",")] if body else []


class Vector(UserDefinedType[list[float]]):
    """pgvector `vector` 欄位（不加 Python 相依，用文字格式轉換）。"""

    cache_ok = True

    def __init__(self, dimensions: int | None = None) -> None:
        self.dimensions = dimensions

    def get_col_spec(self, **kw: Any) -> str:
        return "vector" if self.dimensions is None else f"vector({self.dimensions})"

    def bind_processor(self, dialect: Dialect) -> Any:
        def process(value: list[float] | None) -> str | None:
            return None if value is None else vector_literal(value)

        return process

    def result_processor(self, dialect: Dialect, coltype: object) -> Any:
        def process(value: str | None) -> list[float] | None:
            return None if value is None else parse_vector(value)

        return process


class KnowledgeDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        CheckConstraint(
            "classification IN ('public', 'internal', 'confidential')",
            name="classification_valid",
        ),
        CheckConstraint("status IN ('active', 'disabled', 'deleted')", name="status_valid"),
        CheckConstraint(
            "processing_status IN ('pending', 'processing', 'ready', 'failed')",
            name="processing_status_valid",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "chunk_count >= 0 AND hit_count >= 0 AND size_bytes >= 0", name="non_negative"
        ),
        Index("ix_knowledge_documents_department_id_status", "department_id", "status"),
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("departments.id", ondelete="RESTRICT"), nullable=True
    )
    classification: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    indexed_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_path: Mapped[str] = mapped_column(String(500), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    processing_status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="pending"
    )
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_hit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cloud_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class KnowledgeChunk(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        CheckConstraint("ordinal >= 0", name="ordinal_non_negative"),
        CheckConstraint("token_estimate >= 0", name="token_estimate_non_negative"),
        Index(
            "ix_knowledge_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_version: Mapped[int] = mapped_column(Integer, nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(), nullable=False)
    chunk_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
