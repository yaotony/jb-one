"""`/api/v1/knowledge`：知識庫文件管理與檢索（P6-f，#70）。

- 管理（`knowledge.manage`；範圍見 `services/knowledge.py`）：
  `GET /knowledge/options`、`GET/POST /knowledge/documents`、
  `GET/PATCH/DELETE /knowledge/documents/{id}`、`POST …/{id}/versions`（新檔案）、
  `POST …/{id}/reprocess`、`GET /knowledge/stats`。
- 檢索（`knowledge.read`）：`POST /knowledge/search`（範圍見 `services/knowledge_search.py`）。

上傳沿用附件的類型白名單（去掉圖片）、檔頭檢查與大小限制；抽文字、切段、embedding 由 worker 執行
（`jb_one.process_knowledge_document`），測試可用 `app.state.enqueue_knowledge_document` 換掉。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.api.deps import CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.responses import error_response
from app.models import KnowledgeDocument
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.knowledge import (
    KnowledgeClassification,
    KnowledgeDocumentData,
    KnowledgeDocumentUpdate,
    KnowledgeHitData,
    KnowledgeOptionsData,
    KnowledgeProcessingStatus,
    KnowledgeSearchRequest,
    KnowledgeStatsData,
)
from app.services import attachment_files as files
from app.services import knowledge as service
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.knowledge_search import principal_from_current, search_knowledge
from app.services.scope import DepartmentScope
from jb_one_llm import AIGateway

logger = get_logger(__name__)

_CHUNK = 1024 * 1024
_MULTIPART_OVERHEAD = 64 * 1024


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _too_large(request: Request) -> str:
    limit_mb = _settings(request).knowledge_max_bytes // (1024 * 1024)
    return f"檔案超過 {limit_mb} MB 上限，請壓縮或分割後再上傳"


class _UploadSizeLimitRoute(APIRoute):
    """Content-Length 明顯超過上限時先擋下，不必收完整個檔案（同附件上傳）。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            limit = _settings(request).knowledge_max_bytes + _MULTIPART_OVERHEAD
            length = request.headers.get("content-length", "")
            if length.isdigit() and int(length) > limit:
                return error_response(422, ErrorCode.VALIDATION_ERROR, _too_large(request))
            return await original(request)

        return handler


router = APIRouter(prefix="/knowledge", tags=["knowledge"], route_class=_UploadSizeLimitRoute)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
ManageUser = Annotated[CurrentUser, Depends(require_permissions("knowledge.manage"))]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("knowledge.read"))]
PAGE_MAX = 100


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


async def _scope(session: SessionDep, current: ManageUser) -> DepartmentScope:
    return await service.resolve_knowledge_scope(session, current)


ScopeDep = Annotated[DepartmentScope, Depends(_scope)]


def _enqueue(request: Request, document: KnowledgeDocument) -> None:
    """交給 Celery worker；排程失敗只記日誌，文件停在 pending，可用 reprocess 重試。"""
    enqueue = getattr(request.app.state, "enqueue_knowledge_document", None)
    if enqueue is None:
        from jb_one_worker.tasks import enqueue_knowledge_document

        enqueue = enqueue_knowledge_document
    try:
        enqueue(document.id, document.version)
    except Exception:
        logger.exception("knowledge_enqueue_failed", document_id=str(document.id))


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return


async def _save_upload(request: Request, upload: UploadFile) -> tuple[str, str, str, int]:
    """驗證並存檔；回傳（安全檔名、MIME、相對路徑、大小）。失敗時刪掉已寫的部分。"""
    filename = files.safe_filename(upload.filename or "")
    try:
        mime = files.resolve_mime(filename, upload.content_type)
    except files.AttachmentTypeError:
        mime = ""
    if mime not in service.KNOWLEDGE_MIME_TYPES:
        await upload.close()
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "知識庫只接受 PDF、Word（.docx）、Excel（.xlsx）、Markdown 或純文字（.txt／.csv）",
        )
    settings = _settings(request)
    root = Path(settings.knowledge_root)
    paths = files.storage_paths(root, uuid.uuid4())
    try:
        paths.absolute.parent.mkdir(parents=True, exist_ok=True)
        buffer = bytearray()
        while chunk := await upload.read(_CHUNK):
            buffer.extend(chunk)
            if len(buffer) > settings.knowledge_max_bytes:
                raise AppError(422, ErrorCode.VALIDATION_ERROR, _too_large(request))
        if not buffer:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "檔案是空的")
        data = bytes(buffer)
        files.check_signature(mime, data[:16])
        await asyncio.to_thread(paths.absolute.write_bytes, data)
    except files.AttachmentTypeError as exc:
        _remove_quietly(paths.absolute)
        raise AppError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from None
    except BaseException:
        _remove_quietly(paths.absolute)
        raise
    finally:
        await upload.close()
    return filename, mime, paths.relative, len(data)


def _stored_path(request: Request, relative: str) -> Path | None:
    try:
        return files.resolve_stored(Path(_settings(request).knowledge_root), relative)
    except ValueError:
        return None


@router.get(
    "/options", response_model=SuccessResponse[KnowledgeOptionsData], responses=_errors(401, 403)
)
async def get_options(
    request: Request, session: SessionDep, scope: ScopeDep
) -> SuccessResponse[KnowledgeOptionsData]:
    """上傳表單用：可指定的部門、能否選全公司、分級與「不送雲端」的分級、大小與副檔名限制。"""
    return SuccessResponse(data=await service.options(session, scope, _settings(request)))


@router.get(
    "/documents",
    response_model=SuccessResponse[list[KnowledgeDocumentData]],
    responses=_errors(401, 403),
)
async def list_documents(
    session: SessionDep,
    scope: ScopeDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_MAX)] = 20,
    status: Annotated[str | None, Query(pattern="^(active|disabled)$")] = None,
    classification: KnowledgeClassification | None = None,
    processing_status: KnowledgeProcessingStatus | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> SuccessResponse[list[KnowledgeDocumentData]]:
    """知識文件列表（不含已刪除），依最後更新時間新到舊。"""
    items, total = await service.list_documents(
        session,
        scope,
        page=page,
        page_size=page_size,
        status=status,
        classification=classification,
        processing_status=processing_status,
        q=q.strip() if q else None,
    )
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.post(
    "/documents",
    status_code=201,
    response_model=SuccessResponse[KnowledgeDocumentData],
    responses=_errors(401, 403, 422),
)
async def upload_document(
    request: Request,
    session: SessionDep,
    audit: AuditDep,
    current: ManageUser,
    scope: ScopeDep,
    file: Annotated[UploadFile, File(description="PDF／Word／Excel／Markdown／純文字")],
    title: Annotated[str, Form(min_length=1, max_length=200)],
    classification: Annotated[KnowledgeClassification, Form()],
    department_id: Annotated[str, Form(description="空字串＝全公司")] = "",
) -> SuccessResponse[KnowledgeDocumentData]:
    try:
        department = uuid.UUID(department_id) if department_id.strip() else None
    except ValueError:
        await file.close()
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "部門格式不正確") from None
    try:
        await service.ensure_assignable(session, scope, department)
    except AppError:
        await file.close()
        raise
    filename, mime, relative, size = await _save_upload(request, file)
    settings = _settings(request)
    document = KnowledgeDocument(
        title=title.strip(),
        filename=filename,
        department_id=department,
        classification=classification,
        status="active",
        version=1,
        file_path=relative,
        mime_type=mime,
        size_bytes=size,
        processing_status="pending",
        cloud_allowed=settings.cloud_allowed(classification),
        created_by=current.user.id,
    )
    session.add(document)
    try:
        await session.commit()
    except BaseException:
        stored = _stored_path(request, relative)
        if stored is not None:
            _remove_quietly(stored)
        raise
    await audit.record(
        service.KNOWLEDGE_UPLOADED,
        service.KNOWLEDGE_RESOURCE,
        document.id,
        {
            "title": document.title,
            "filename": filename,
            "mime": mime,
            "size_bytes": size,
            "department_id": department,
            "classification": classification,
            "cloud_allowed": document.cloud_allowed,
        },
    )
    _enqueue(request, document)
    return SuccessResponse(data=await service.serialize_one(session, document))


@router.get(
    "/stats", response_model=SuccessResponse[KnowledgeStatsData], responses=_errors(401, 403)
)
async def get_stats(session: SessionDep, scope: ScopeDep) -> SuccessResponse[KnowledgeStatsData]:
    """文件數、各狀態數、最常被引用前 10、從未命中與不可被 AI 使用的文件數。"""
    return SuccessResponse(data=await service.stats(session, scope))


@router.get(
    "/documents/{document_id}",
    response_model=SuccessResponse[KnowledgeDocumentData],
    responses=_errors(401, 403, 404),
)
async def get_document(
    document_id: uuid.UUID, session: SessionDep, scope: ScopeDep
) -> SuccessResponse[KnowledgeDocumentData]:
    document = await service.visible_document(session, scope, document_id)
    return SuccessResponse(data=await service.serialize_one(session, document))


@router.patch(
    "/documents/{document_id}",
    response_model=SuccessResponse[KnowledgeDocumentData],
    responses=_errors(401, 403, 404, 422),
)
async def update_document(
    request: Request,
    document_id: uuid.UUID,
    payload: KnowledgeDocumentUpdate,
    session: SessionDep,
    audit: AuditDep,
    scope: ScopeDep,
) -> SuccessResponse[KnowledgeDocumentData]:
    """改標題、部門（null＝全公司）、分級、啟用／停用。分級變成不送雲端時立刻刪除向量；
    從不送雲端改回允許時自動重新處理。停用後立刻不再被檢索。"""
    document = await service.visible_document(session, scope, document_id, lock=True)
    audits: list[tuple[str, dict[str, Any]]] = []
    needs_processing = False

    if payload.title is not None and payload.title.strip() != document.title:
        audits.append(
            (
                service.KNOWLEDGE_UPDATED,
                {"title": {"from": document.title, "to": payload.title.strip()}},
            )
        )
        document.title = payload.title.strip()

    if (
        "department_id" in payload.model_fields_set
        and payload.department_id != document.department_id
    ):
        await service.ensure_assignable(session, scope, payload.department_id)
        audits.append(
            (
                service.KNOWLEDGE_DEPARTMENT_CHANGED,
                {"from": document.department_id, "to": payload.department_id},
            )
        )
        document.department_id = payload.department_id

    if payload.classification is not None and payload.classification != document.classification:
        settings = _settings(request)
        was_allowed = document.cloud_allowed
        now_allowed = settings.cloud_allowed(payload.classification)
        details: dict[str, Any] = {
            "from": document.classification,
            "to": payload.classification,
            "cloud_allowed": now_allowed,
        }
        document.classification = payload.classification
        document.cloud_allowed = now_allowed
        if was_allowed and not now_allowed:
            details["chunks_removed"] = await service.clear_vectors(session, document)
            if document.processing_status != "processing":
                document.processing_status = "ready"
                document.processing_error = None
        elif now_allowed and not was_allowed:
            document.processing_status = "pending"
            document.processing_error = None
            needs_processing = True
        audits.append((service.KNOWLEDGE_CLASSIFICATION_CHANGED, details))

    if payload.status is not None and payload.status != document.status:
        audits.append(
            (
                service.KNOWLEDGE_DISABLED
                if payload.status == "disabled"
                else service.KNOWLEDGE_ENABLED,
                {"from": document.status, "to": payload.status},
            )
        )
        document.status = payload.status

    await session.commit()
    for action, details in audits:
        await audit.record(action, service.KNOWLEDGE_RESOURCE, document.id, details)
    if needs_processing:
        _enqueue(request, document)
    return SuccessResponse(data=await service.serialize_one(session, document))


@router.delete(
    "/documents/{document_id}",
    response_model=SuccessResponse[KnowledgeDocumentData],
    responses=_errors(401, 403, 404),
)
async def delete_document(
    document_id: uuid.UUID, session: SessionDep, audit: AuditDep, scope: ScopeDep
) -> SuccessResponse[KnowledgeDocumentData]:
    """軟刪除：狀態改為 deleted，並刪除所有段落與向量（之後列表、檢索都看不到）。"""
    document = await service.visible_document(session, scope, document_id, lock=True)
    removed = await service.clear_vectors(session, document)
    document.status = "deleted"
    await session.commit()
    await audit.record(
        service.KNOWLEDGE_DELETED,
        service.KNOWLEDGE_RESOURCE,
        document.id,
        {"title": document.title, "chunks_removed": removed},
    )
    return SuccessResponse(data=await service.serialize_one(session, document))


@router.post(
    "/documents/{document_id}/versions",
    response_model=SuccessResponse[KnowledgeDocumentData],
    responses=_errors(401, 403, 404, 422),
)
async def upload_version(
    request: Request,
    document_id: uuid.UUID,
    session: SessionDep,
    audit: AuditDep,
    scope: ScopeDep,
    file: Annotated[UploadFile, File(description="新版本的檔案")],
) -> SuccessResponse[KnowledgeDocumentData]:
    """上傳新版本：版本 +1、重新處理；新版可用前檢索仍用舊版段落，可用後舊版段落刪除。"""
    try:
        await service.visible_document(session, scope, document_id)
    except AppError:
        await file.close()
        raise
    await session.rollback()
    filename, mime, relative, size = await _save_upload(request, file)
    try:
        document = await service.visible_document(session, scope, document_id, lock=True)
    except AppError:
        stored = _stored_path(request, relative)
        if stored is not None:
            _remove_quietly(stored)
        raise
    previous_path = document.file_path
    previous_version = document.version
    document.filename = filename
    document.mime_type = mime
    document.file_path = relative
    document.size_bytes = size
    document.version = previous_version + 1
    document.processing_status = "pending"
    document.processing_error = None
    await session.commit()
    old = _stored_path(request, previous_path)
    if old is not None:
        _remove_quietly(old)
    await audit.record(
        service.KNOWLEDGE_VERSION_UPLOADED,
        service.KNOWLEDGE_RESOURCE,
        document.id,
        {
            "from_version": previous_version,
            "to_version": document.version,
            "filename": filename,
            "mime": mime,
            "size_bytes": size,
        },
    )
    _enqueue(request, document)
    return SuccessResponse(data=await service.serialize_one(session, document))


@router.post(
    "/documents/{document_id}/reprocess",
    response_model=SuccessResponse[KnowledgeDocumentData],
    responses=_errors(401, 403, 404),
)
async def reprocess_document(
    request: Request, document_id: uuid.UUID, session: SessionDep, audit: AuditDep, scope: ScopeDep
) -> SuccessResponse[KnowledgeDocumentData]:
    """重新處理目前版本（失敗後重試，或改了切段設定後重建向量）。"""
    document = await service.visible_document(session, scope, document_id, lock=True)
    previous = document.processing_status
    document.processing_status = "pending"
    document.processing_error = None
    await session.commit()
    await audit.record(
        service.KNOWLEDGE_REPROCESS_REQUESTED,
        service.KNOWLEDGE_RESOURCE,
        document.id,
        {"version": document.version, "previous_processing_status": previous},
    )
    _enqueue(request, document)
    return SuccessResponse(data=await service.serialize_one(session, document))


@router.post(
    "/search",
    response_model=SuccessResponse[list[KnowledgeHitData]],
    responses=_errors(401, 403, 422, 429, 502, 503, 504),
)
async def search(
    request: Request, payload: KnowledgeSearchRequest, session: SessionDep, current: ReadUser
) -> SuccessResponse[list[KnowledgeHitData]]:
    """檢索：只回傳使用者部門含下層與全公司、啟用中且有向量的文件段落，依相似度排序。"""
    gateway: AIGateway = request.app.state.ai_gateway
    hits = await search_knowledge(
        session,
        gateway=gateway,
        settings=_settings(request),
        query=payload.query,
        user=principal_from_current(current),
        project_id=payload.project_id,
        limit=payload.limit,
    )
    return SuccessResponse(
        data=[
            KnowledgeHitData(
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                document_title=hit.document_title,
                document_version=hit.document_version,
                ordinal=hit.ordinal,
                content=hit.content,
                score=hit.score,
                classification=hit.classification,
                department_id=hit.department_id,
            )
            for hit in hits
        ]
    )
