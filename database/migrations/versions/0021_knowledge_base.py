"""知識庫：pgvector、knowledge_documents、knowledge_chunks、llm_calls.call_type（P6-f，#70）。

- `CREATE EXTENSION IF NOT EXISTS vector`（compose 的 postgres 是 pgvector 映像）。
- `knowledge_chunks.embedding` 的維度在 upgrade 當下讀環境變數 `AI_EMBEDDING_DIMENSIONS`
  （預設 1024，必須和 AI Gateway 的設定一致；HNSW 上限 2000）。之後要換維度＝新 migration
  改欄位型別並重新處理全部文件。
- HNSW 索引（`vector_cosine_ops`）給 cosine 距離排序；另有 chunks(document_id)、
  documents(department_id, status)。
- `llm_calls.call_type`：`completion`／`embedding`，既有資料預設 completion。
- 降級：刪兩張表與 call_type 欄位；**不** DROP EXTENSION（同一個資料庫可能有其他用途，
  且移除 extension 需要超級使用者）。

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-25 12:00:00.000000+00:00
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MAX_HNSW_DIMENSIONS = 2000


def _dimensions() -> int:
    raw = os.environ.get("AI_EMBEDDING_DIMENSIONS", "").strip() or "1024"
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError("AI_EMBEDDING_DIMENSIONS 必須是整數") from None
    if not 1 <= value <= _MAX_HNSW_DIMENSIONS:
        raise RuntimeError(f"AI_EMBEDDING_DIMENSIONS 必須介於 1 到 {_MAX_HNSW_DIMENSIONS}")
    return value


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.add_column(
        "llm_calls",
        sa.Column("call_type", sa.String(length=20), server_default="completion", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_llm_calls_call_type_valid"),
        "llm_calls",
        "call_type IN ('completion', 'embedding')",
    )

    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("department_id", sa.Uuid(), nullable=True),
        sa.Column("classification", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("indexed_version", sa.Integer(), nullable=True),
        sa.Column("file_path", sa.String(length=500), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "processing_status", sa.String(length=20), server_default="pending", nullable=False
        ),
        sa.Column("processing_error", sa.Text(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("chunk_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("hit_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_hit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cloud_allowed", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "classification IN ('public', 'internal', 'confidential')",
            name=op.f("ck_knowledge_documents_classification_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled', 'deleted')",
            name=op.f("ck_knowledge_documents_status_valid"),
        ),
        sa.CheckConstraint(
            "processing_status IN ('pending', 'processing', 'ready', 'failed')",
            name=op.f("ck_knowledge_documents_processing_status_valid"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_knowledge_documents_version_positive")),
        sa.CheckConstraint(
            "chunk_count >= 0 AND hit_count >= 0 AND size_bytes >= 0",
            name=op.f("ck_knowledge_documents_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_knowledge_documents_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_knowledge_documents_department_id_departments"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_documents")),
    )
    op.create_index(
        "ix_knowledge_documents_department_id_status",
        "knowledge_documents",
        ["department_id", "status"],
        unique=False,
    )

    dimensions = _dimensions()
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_estimate", sa.Integer(), nullable=False),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_knowledge_chunks_ordinal_non_negative")),
        sa.CheckConstraint(
            "token_estimate >= 0", name=op.f("ck_knowledge_chunks_token_estimate_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["knowledge_documents.id"],
            name=op.f("fk_knowledge_chunks_document_id_knowledge_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_chunks")),
    )
    # vector(N) 沒有 SQLAlchemy 內建型別，用 DDL 加欄位（維度由環境變數決定）。型別參數不能用
    # bindparam；dimensions 已由 _dimensions() 驗證為 1～2000 的整數，不是外部字串，故標記例外。
    op.execute(  # nosemgrep: py-sql-string-formatting
        f"ALTER TABLE knowledge_chunks ADD COLUMN embedding vector({dimensions}) NOT NULL"
    )
    op.create_index(
        "ix_knowledge_chunks_document_id", "knowledge_chunks", ["document_id"], unique=False
    )
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_embedding_hnsw ON knowledge_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.drop_index("ix_knowledge_chunks_embedding_hnsw", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_document_id", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")
    op.drop_index("ix_knowledge_documents_department_id_status", table_name="knowledge_documents")
    op.drop_table("knowledge_documents")
    op.drop_constraint(op.f("ck_llm_calls_call_type_valid"), "llm_calls", type_="check")
    op.drop_column("llm_calls", "call_type")
