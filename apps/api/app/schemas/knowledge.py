"""知識庫的請求與回應 schema（P6-f，#70）。前端型別在 packages/shared-types/src/knowledge.ts。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

KnowledgeClassification = Literal["public", "internal", "confidential"]
KnowledgeStatus = Literal["active", "disabled", "deleted"]
KnowledgeProcessingStatus = Literal["pending", "processing", "ready", "failed"]


class KnowledgeDocumentData(BaseModel):
    id: uuid.UUID
    title: str
    filename: str
    department_id: uuid.UUID | None = Field(description="NULL＝全公司")
    department_name: str | None
    classification: KnowledgeClassification
    status: KnowledgeStatus
    version: int = Field(description="最新上傳的版本")
    indexed_version: int | None = Field(description="目前可被檢索的段落版本；NULL＝沒有")
    mime_type: str
    size_bytes: int
    processing_status: KnowledgeProcessingStatus
    processing_error: str | None
    chunk_count: int
    hit_count: int
    last_hit_at: datetime | None
    cloud_allowed: bool
    ai_usable: bool = Field(description="false＝分級設定為不送雲端，不產生向量、不可被 AI 使用")
    searchable: bool = Field(description="目前會不會被檢索命中（啟用、有向量）")
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    # 明確傳 null 代表改成全公司，用 model_fields_set 判斷有沒有帶這個欄位
    department_id: uuid.UUID | None = None
    classification: KnowledgeClassification | None = None
    status: Literal["active", "disabled"] | None = None


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    project_id: uuid.UUID | None = None
    limit: int = Field(default=8, ge=1, le=100)


class KnowledgeHitData(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    document_version: int
    ordinal: int
    content: str
    score: float = Field(description="cosine 相似度（1 最相近）")
    classification: KnowledgeClassification
    department_id: uuid.UUID | None


class KnowledgeTopDocument(BaseModel):
    id: uuid.UUID
    title: str
    hit_count: int
    last_hit_at: datetime | None


class KnowledgeStatusCounts(BaseModel):
    active: int = 0
    disabled: int = 0


class KnowledgeProcessingCounts(BaseModel):
    pending: int = 0
    processing: int = 0
    ready: int = 0
    failed: int = 0


class KnowledgeStatsData(BaseModel):
    total_documents: int
    by_status: KnowledgeStatusCounts
    by_processing_status: KnowledgeProcessingCounts
    never_hit_documents: int
    ai_unusable_documents: int
    top_documents: list[KnowledgeTopDocument]


class KnowledgeDepartmentOption(BaseModel):
    id: uuid.UUID
    name: str
    depth: int


class KnowledgeOptionsData(BaseModel):
    departments: list[KnowledgeDepartmentOption]
    allow_company_wide: bool
    classifications: list[KnowledgeClassification]
    cloud_blocked_classifications: list[KnowledgeClassification]
    max_upload_bytes: int
    accepted_extensions: list[str]
