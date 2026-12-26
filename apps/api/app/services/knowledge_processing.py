"""知識文件處理（P6-f，#70）：worker 任務 `jb_one.process_knowledge_document` 的本體。

流程（每一步都先確認文件仍是同一個版本、沒被刪除；不是就放棄，交給新的任務）：
1. 認領：`processing_status = processing`，依目前設定重算 `cloud_allowed`。
2. `cloud_allowed` 為 False：刪除既有段落、`indexed_version = NULL`、標 `ready`（不可被 AI 使用）。
3. 讀檔 → 抽文字（沿用附件的 `extract_text`）→ 切段 → 分批 `AIGateway.embed()`。
4. 同一個交易：刪除這份文件所有段落（含舊版）→ 寫入新段落 → `indexed_version = version`、`ready`。
   新版處理期間檢索仍用舊版段落；換版是原子的。
5. 任何失敗：`failed` 與給人看的原因（不含檔案內容），可用 reprocess 重試。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import KnowledgeSettings
from app.models import KnowledgeChunk, KnowledgeDocument
from app.services import attachment_files as files
from app.services.knowledge_chunking import TextChunk, chunk_text
from jb_one_llm import AIGateway, GatewayError, RequestMetadata

logger = logging.getLogger("jb_one.knowledge")

ProcessResult = Literal["ready", "failed", "skipped"]
_ERROR_MAX_CHARS = 1000


class KnowledgeProcessingError(Exception):
    """可直接給使用者看的處理失敗原因。"""


async def embedding_column_dimensions(session: AsyncSession) -> int | None:
    """資料庫 `knowledge_chunks.embedding` 的 vector(N) 維度（pgvector 的 atttypmod 就是 N）。"""
    value = await session.scalar(
        text(
            "SELECT atttypmod FROM pg_attribute "
            "WHERE attrelid = 'knowledge_chunks'::regclass AND attname = 'embedding'"
        )
    )
    return None if value is None or int(value) <= 0 else int(value)


async def _locked(
    session: AsyncSession, document_id: uuid.UUID, version: int
) -> KnowledgeDocument | None:
    document = await session.get(KnowledgeDocument, document_id, with_for_update=True)
    if document is None or document.status == "deleted" or document.version != version:
        return None
    return document


async def _mark_failed(
    factory: async_sessionmaker[AsyncSession], document_id: uuid.UUID, version: int, reason: str
) -> ProcessResult:
    async with factory() as session:
        document = await _locked(session, document_id, version)
        if document is None:
            return "skipped"
        document.processing_status = "failed"
        document.processing_error = reason[:_ERROR_MAX_CHARS]
        document.processed_at = datetime.now(UTC)
        await session.commit()
    return "failed"


async def _mark_blocked(
    factory: async_sessionmaker[AsyncSession], document_id: uuid.UUID, version: int
) -> ProcessResult:
    async with factory() as session:
        document = await _locked(session, document_id, version)
        if document is None:
            return "skipped"
        await session.execute(
            delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        )
        document.cloud_allowed = False
        document.indexed_version = None
        document.chunk_count = 0
        document.processing_status = "ready"
        document.processing_error = None
        document.processed_at = datetime.now(UTC)
        await session.commit()
    return "ready"


def _read_text(root: Path, relative: str, mime: str) -> str:
    try:
        data = files.resolve_stored(root, relative).read_bytes()
    except (OSError, ValueError) as exc:
        raise KnowledgeProcessingError("找不到原始檔案或無法讀取，請重新上傳") from exc
    text_value = files.extract_text(mime, data)
    if not text_value:
        raise KnowledgeProcessingError("文件沒有可抽取的文字（可能是掃描檔或空白文件）")
    return text_value


async def process_document(
    factory: async_sessionmaker[AsyncSession],
    gateway: AIGateway,
    settings: KnowledgeSettings,
    document_id: uuid.UUID,
    version: int,
) -> ProcessResult:
    async with factory() as session:
        document = await _locked(session, document_id, version)
        if document is None:
            return "skipped"
        cloud_allowed = settings.cloud_allowed(document.classification)
        document.cloud_allowed = cloud_allowed
        document.processing_status = "processing"
        document.processing_error = None
        relative, mime = document.file_path, document.mime_type
        filename, created_by = document.filename, document.created_by
        await session.commit()

    if not cloud_allowed:
        return await _mark_blocked(factory, document_id, version)

    try:
        async with factory() as session:
            column_dims = await embedding_column_dimensions(session)
        if column_dims is not None and column_dims != gateway.embedding_dimensions:
            raise KnowledgeProcessingError(
                f"向量維度設定（AI_EMBEDDING_DIMENSIONS={gateway.embedding_dimensions}）"
                f"和資料庫欄位 vector({column_dims}) 不一致，請聯絡資訊中心"
            )
        full_text = await asyncio.to_thread(
            _read_text, Path(settings.knowledge_root), relative, mime
        )
        chunks = chunk_text(
            full_text,
            max_tokens=settings.knowledge_chunk_tokens,
            overlap=settings.knowledge_chunk_overlap,
        )
        if not chunks:
            raise KnowledgeProcessingError("文件沒有可抽取的文字（可能是掃描檔或空白文件）")
        vectors: list[list[float]] = []
        batch = gateway.embedding_max_batch
        metadata = RequestMetadata(user_id=created_by)
        for start in range(0, len(chunks), batch):
            part = chunks[start : start + batch]
            response = await gateway.embed(
                [chunk.content for chunk in part], metadata=metadata, input_type="document"
            )
            vectors.extend(response.vectors)
    except (KnowledgeProcessingError, files.UnreadableFileError, GatewayError) as exc:
        message = exc.message if isinstance(exc, GatewayError) else str(exc)
        return await _mark_failed(factory, document_id, version, message)
    except Exception:
        logger.exception("knowledge_processing_failed document_id=%s", document_id)
        return await _mark_failed(
            factory, document_id, version, "處理失敗（內部錯誤），請重試或聯絡資訊中心"
        )

    return await _write_chunks(
        factory, settings, document_id, version, chunks, vectors, filename, mime
    )


async def _write_chunks(
    factory: async_sessionmaker[AsyncSession],
    settings: KnowledgeSettings,
    document_id: uuid.UUID,
    version: int,
    chunks: list[TextChunk],
    vectors: list[list[float]],
    filename: str,
    mime: str,
) -> ProcessResult:
    async with factory() as session:
        document = await _locked(session, document_id, version)
        if document is None:
            return "skipped"
        if not settings.cloud_allowed(document.classification):
            # 處理期間分級被改成不送雲端：不寫入（向量已產生但丟棄）
            await session.rollback()
            return await _mark_blocked(factory, document_id, version)
        await session.execute(
            delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        )
        session.add_all(
            KnowledgeChunk(
                document_id=document_id,
                document_version=version,
                ordinal=chunk.ordinal,
                content=chunk.content,
                token_estimate=chunk.token_estimate,
                embedding=vector,
                chunk_metadata={"filename": filename, "mime_type": mime},
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        )
        document.indexed_version = version
        document.chunk_count = len(chunks)
        document.processing_status = "ready"
        document.processing_error = None
        document.processed_at = datetime.now(UTC)
        await session.commit()
    return "ready"
