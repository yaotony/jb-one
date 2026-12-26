"""知識文件管理（P6-f，#70）：範圍判斷、序列化、列表、統計、選項與狀態變更。

範圍（`knowledge.manage`）：
- System Admin、IT Admin：全部文件，可指定任何部門或全公司。
- 其他持有 `knowledge.manage` 的人（Department Admin 或自訂角色）：只看得到、管得到
  部門在自己部門樹（含下層）內的文件；不能指定全公司，也看不到全公司文件。
  範圍外的文件一律 404（不透露存在），指定範圍外的部門 403。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Select, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.config import KnowledgeSettings
from app.core.errors import AppError
from app.models import Department, KnowledgeChunk, KnowledgeDocument
from app.schemas.common import ErrorCode
from app.schemas.knowledge import (
    KnowledgeDepartmentOption,
    KnowledgeDocumentData,
    KnowledgeOptionsData,
    KnowledgeProcessingCounts,
    KnowledgeStatsData,
    KnowledgeStatusCounts,
    KnowledgeTopDocument,
)
from app.services import attachment_files as files
from app.services.department_tree import department_subtree_ids
from app.services.knowledge_search import KNOWLEDGE_UNRESTRICTED_ROLES
from app.services.scope import DepartmentScope

KNOWLEDGE_RESOURCE = "knowledge_document"
# 稽核動作
KNOWLEDGE_UPLOADED = "knowledge_document.uploaded"
KNOWLEDGE_VERSION_UPLOADED = "knowledge_document.version_uploaded"
KNOWLEDGE_UPDATED = "knowledge_document.updated"
KNOWLEDGE_CLASSIFICATION_CHANGED = "knowledge_document.classification_changed"
KNOWLEDGE_DEPARTMENT_CHANGED = "knowledge_document.department_changed"
KNOWLEDGE_DISABLED = "knowledge_document.disabled"
KNOWLEDGE_ENABLED = "knowledge_document.enabled"
KNOWLEDGE_DELETED = "knowledge_document.deleted"
KNOWLEDGE_REPROCESS_REQUESTED = "knowledge_document.reprocess_requested"

# 知識庫接受的類型：附件白名單去掉圖片（辨識圖片不在本票）
KNOWLEDGE_EXTENSIONS: tuple[str, ...] = (
    ".pdf",
    ".docx",
    ".xlsx",
    ".txt",
    ".md",
    ".markdown",
    ".csv",
)
KNOWLEDGE_MIME_TYPES = frozenset(files.ALLOWED_MIME_TYPES - files.IMAGE_TYPES)
CLASSIFICATIONS: tuple[str, ...] = ("public", "internal", "confidential")


def not_found() -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, "找不到這份知識文件")


async def resolve_knowledge_scope(session: AsyncSession, current: CurrentUser) -> DepartmentScope:
    if KNOWLEDGE_UNRESTRICTED_ROLES & set(current.roles):
        return DepartmentScope(None)
    return DepartmentScope(await department_subtree_ids(session, current.user.department_id))


def _scoped(stmt: Select[Any], scope: DepartmentScope) -> Select[Any]:
    stmt = stmt.where(KnowledgeDocument.status != "deleted")
    if scope.department_ids is not None:
        stmt = stmt.where(KnowledgeDocument.department_id.in_(scope.department_ids))
    return stmt


async def visible_document(
    session: AsyncSession, scope: DepartmentScope, document_id: uuid.UUID, *, lock: bool = False
) -> KnowledgeDocument:
    stmt = _scoped(select(KnowledgeDocument).where(KnowledgeDocument.id == document_id), scope)
    if lock:
        stmt = stmt.with_for_update()
    document: KnowledgeDocument | None = await session.scalar(stmt)
    if document is None:
        raise not_found()
    return document


async def ensure_assignable(
    session: AsyncSession, scope: DepartmentScope, department_id: uuid.UUID | None
) -> None:
    if department_id is None:
        if not scope.unrestricted:
            raise AppError(
                403, ErrorCode.FORBIDDEN, "部門管理者只能指定自己部門的文件，不能設為全公司"
            )
        return
    if await session.get(Department, department_id) is None:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "找不到指定的部門")
    scope.require(department_id, "不能把文件指定給你的部門範圍以外的部門")


def is_searchable(document: KnowledgeDocument) -> bool:
    return (
        document.status == "active"
        and document.cloud_allowed
        and document.indexed_version is not None
        and document.chunk_count > 0
    )


async def department_names(
    session: AsyncSession, ids: set[uuid.UUID | None]
) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = await session.execute(
        select(Department.id, Department.name).where(Department.id.in_(wanted))
    )
    return {row.id: row.name for row in rows}


def serialize(document: KnowledgeDocument, names: dict[uuid.UUID, str]) -> KnowledgeDocumentData:
    return KnowledgeDocumentData(
        id=document.id,
        title=document.title,
        filename=document.filename,
        department_id=document.department_id,
        department_name=None
        if document.department_id is None
        else names.get(document.department_id),
        classification=document.classification,
        status=document.status,
        version=document.version,
        indexed_version=document.indexed_version,
        mime_type=document.mime_type,
        size_bytes=document.size_bytes,
        processing_status=document.processing_status,
        processing_error=document.processing_error,
        chunk_count=document.chunk_count,
        hit_count=document.hit_count,
        last_hit_at=document.last_hit_at,
        cloud_allowed=document.cloud_allowed,
        ai_usable=document.cloud_allowed,
        searchable=is_searchable(document),
        created_by=document.created_by,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


async def serialize_one(
    session: AsyncSession, document: KnowledgeDocument
) -> KnowledgeDocumentData:
    await session.refresh(document)
    return serialize(document, await department_names(session, {document.department_id}))


async def list_documents(
    session: AsyncSession,
    scope: DepartmentScope,
    *,
    page: int,
    page_size: int,
    status: str | None = None,
    classification: str | None = None,
    processing_status: str | None = None,
    q: str | None = None,
) -> tuple[list[KnowledgeDocumentData], int]:
    stmt = _scoped(select(KnowledgeDocument), scope)
    if status:
        stmt = stmt.where(KnowledgeDocument.status == status)
    if classification:
        stmt = stmt.where(KnowledgeDocument.classification == classification)
    if processing_status:
        stmt = stmt.where(KnowledgeDocument.processing_status == processing_status)
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(
            or_(
                KnowledgeDocument.title.ilike(pattern, escape="\\"),
                KnowledgeDocument.filename.ilike(pattern, escape="\\"),
            )
        )
    total = int(await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    documents = list(
        (
            await session.scalars(
                stmt.order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id)
                .limit(page_size)
                .offset((page - 1) * page_size)
            )
        ).all()
    )
    names = await department_names(session, {d.department_id for d in documents})
    return [serialize(d, names) for d in documents], total


async def stats(session: AsyncSession, scope: DepartmentScope) -> KnowledgeStatsData:
    base = _scoped(select(KnowledgeDocument), scope).subquery()
    status_rows = await session.execute(select(base.c.status, func.count()).group_by(base.c.status))
    by_status = {row[0]: int(row[1]) for row in status_rows}
    processing_rows = await session.execute(
        select(base.c.processing_status, func.count()).group_by(base.c.processing_status)
    )
    by_processing = {row[0]: int(row[1]) for row in processing_rows}
    never_hit = await session.scalar(
        select(func.count()).select_from(base).where(base.c.hit_count == 0)
    )
    unusable = await session.scalar(
        select(func.count()).select_from(base).where(base.c.cloud_allowed.is_(False))
    )
    top_rows = await session.execute(
        select(base.c.id, base.c.title, base.c.hit_count, base.c.last_hit_at)
        .where(base.c.hit_count > 0)
        .order_by(base.c.hit_count.desc(), base.c.last_hit_at.desc().nulls_last())
        .limit(10)
    )
    return KnowledgeStatsData(
        total_documents=sum(by_status.values()),
        by_status=KnowledgeStatusCounts(
            active=by_status.get("active", 0), disabled=by_status.get("disabled", 0)
        ),
        by_processing_status=KnowledgeProcessingCounts(
            **{
                key: by_processing.get(key, 0)
                for key in ("pending", "processing", "ready", "failed")
            }
        ),
        never_hit_documents=int(never_hit or 0),
        ai_unusable_documents=int(unusable or 0),
        top_documents=[
            KnowledgeTopDocument(
                id=row.id, title=row.title, hit_count=row.hit_count, last_hit_at=row.last_hit_at
            )
            for row in top_rows
        ],
    )


async def options(
    session: AsyncSession, scope: DepartmentScope, settings: KnowledgeSettings
) -> KnowledgeOptionsData:
    stmt = select(Department.id, Department.name, Department.parent_id)
    if scope.department_ids is not None:
        stmt = stmt.where(Department.id.in_(scope.department_ids))
    rows = list((await session.execute(stmt)).all())
    visible = {row.id for row in rows}
    children: dict[uuid.UUID | None, list[Any]] = {}
    for row in rows:
        key = row.parent_id if row.parent_id in visible else None
        children.setdefault(key, []).append(row)
    for siblings in children.values():
        siblings.sort(key=lambda r: r.name)
    items: list[KnowledgeDepartmentOption] = []

    def walk(parent: uuid.UUID | None, depth: int) -> None:
        for row in children.get(parent, []):
            items.append(KnowledgeDepartmentOption(id=row.id, name=row.name, depth=depth))
            walk(row.id, depth + 1)

    walk(None, 0)
    return KnowledgeOptionsData(
        departments=items,
        allow_company_wide=scope.unrestricted,
        classifications=list(CLASSIFICATIONS),
        cloud_blocked_classifications=[
            c for c in CLASSIFICATIONS if c in settings.cloud_blocked_classifications
        ],
        max_upload_bytes=settings.knowledge_max_bytes,
        accepted_extensions=list(KNOWLEDGE_EXTENSIONS),
    )


async def clear_vectors(session: AsyncSession, document: KnowledgeDocument) -> int:
    """刪除這份文件所有段落與向量；回傳刪除筆數。呼叫端負責 commit。"""
    result = await session.execute(
        delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
    )
    document.indexed_version = None
    document.chunk_count = 0
    return int(getattr(result, "rowcount", 0) or 0)
