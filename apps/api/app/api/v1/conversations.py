"""對話、訊息、附件 API（P2-b，#26；這張票沒有 AI 回應）。

- `GET/POST /projects/{id}/conversations`、`PATCH /conversations/{id}`（改名、封存）
- `GET/POST /conversations/{id}/messages`（列表舊到新、分頁）
- `POST /projects/{id}/attachments`（multipart，欄位 `file`，可帶 `conversation_id`）
- `GET /attachments/{id}`（下載）、`GET /attachments/{id}/thumbnail`（圖片縮圖）

權限見 `services/conversation_access.py`：看不到所屬專案一律 404；Auditor 寫入 403。
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.api.deps import CurrentUser, require_permissions
from app.core.config import Settings
from app.core.database import get_session
from app.core.errors import AppError
from app.core.responses import error_response
from app.models import Attachment, Conversation, Message
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.conversation import (
    AttachmentData,
    ConversationCreate,
    ConversationData,
    ConversationStatus,
    ConversationUpdate,
    MessageCreate,
    MessageData,
)
from app.services import attachment_files as files
from app.services import clarification
from app.services.audit import AuditRecorder, get_audit_recorder
from app.services.conversation_access import (
    claim_attachments,
    ensure_writable,
    not_found,
    serialize_attachment,
    serialize_conversations,
    serialize_messages,
    visible_attachment,
    visible_conversation,
    visible_project,
)
from app.services.project_scope import build_scope
from app.services.task_events import publish_events


class _UploadSizeLimitRoute(APIRoute):
    """multipart 會在端點執行前整份讀完；Content-Length 明顯超過上限時先擋下，不必收完整個檔案。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            limit = _settings(request).attachment_max_bytes + _MULTIPART_OVERHEAD
            length = request.headers.get("content-length", "")
            if length.isdigit() and int(length) > limit:
                return error_response(422, ErrorCode.VALIDATION_ERROR, _too_large(request))
            return await original(request)

        return handler


router = APIRouter(tags=["conversations"], route_class=_UploadSizeLimitRoute)

ReadUser = Annotated[CurrentUser, Depends(require_permissions("conversations.read"))]
WriteUser = Annotated[CurrentUser, Depends(require_permissions("conversations.write"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]

CONVERSATION_PAGE_MAX = 100
MESSAGE_PAGE_MAX = 200
_CHUNK = 1024 * 1024
_MULTIPART_OVERHEAD = 64 * 1024  # multipart 邊界與其他欄位


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _attachment_root(request: Request) -> Path:
    return Path(_settings(request).attachment_root)


def _too_large(request: Request) -> str:
    limit_mb = _settings(request).attachment_max_bytes // (1024 * 1024)
    return f"檔案超過 {limit_mb} MB 上限，請壓縮或分割後再上傳"


# ---- 對話 ----


@router.get(
    "/projects/{project_id}/conversations",
    response_model=SuccessResponse[list[ConversationData]],
    responses=_errors(401, 403, 404),
)
async def list_conversations(
    project_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    status: Annotated[ConversationStatus | None, Query(description="只看某個狀態")] = None,
    include_archived: Annotated[bool, Query(description="沒指定 status 時是否含已封存")] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=CONVERSATION_PAGE_MAX)] = 50,
) -> SuccessResponse[list[ConversationData]]:
    """專案的對話，最近有訊息的在前（沒有訊息的依建立時間）。預設不含已封存。"""
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, project_id)
    base = select(Conversation).where(Conversation.project_id == project.id)
    if status is not None:
        base = base.where(Conversation.status == status)
    elif not include_archived:
        base = base.where(Conversation.status != "archived")
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    activity = func.coalesce(Conversation.last_message_at, Conversation.created_at)
    rows = await session.scalars(
        base.order_by(activity.desc(), Conversation.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = await serialize_conversations(session, rows.all())
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.post(
    "/projects/{project_id}/conversations",
    status_code=201,
    response_model=SuccessResponse[ConversationData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def create_conversation(
    project_id: uuid.UUID,
    payload: ConversationCreate,
    current: WriteUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ConversationData]:
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, project_id)
    await ensure_writable(session, scope, project)

    conversation = Conversation(
        project_id=project.id, title=payload.title, created_by=current.user.id
    )
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)

    await audit.record(
        "conversation.create",
        "conversation",
        conversation.id,
        {"project_id": project.id, "title": conversation.title},
    )
    return SuccessResponse(data=(await serialize_conversations(session, [conversation]))[0])


@router.patch(
    "/conversations/{conversation_id}",
    response_model=SuccessResponse[ConversationData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def update_conversation(
    conversation_id: uuid.UUID,
    payload: ConversationUpdate,
    current: WriteUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[ConversationData]:
    """改名或封存（status=archived）／取消封存（status=open）。"""
    scope = await build_scope(session, current)
    conversation, project = await visible_conversation(session, scope, conversation_id)
    await ensure_writable(session, scope, project)

    changes: dict[str, Any] = {}
    if payload.title is not None and payload.title != conversation.title:
        changes["title"] = payload.title
    if payload.status is not None and payload.status != conversation.status:
        changes["status"] = payload.status
    for field, value in changes.items():
        setattr(conversation, field, value)
    if changes:
        await session.commit()
        await session.refresh(conversation)
        await audit.record(
            "conversation.update",
            "conversation",
            conversation.id,
            {"project_id": project.id, "fields": sorted(changes), "status": conversation.status},
        )
    return SuccessResponse(data=(await serialize_conversations(session, [conversation]))[0])


# ---- 訊息 ----


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=SuccessResponse[list[MessageData]],
    responses=_errors(401, 403, 404),
)
async def list_messages(
    conversation_id: uuid.UUID,
    current: ReadUser,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MESSAGE_PAGE_MAX)] = 50,
) -> SuccessResponse[list[MessageData]]:
    """訊息由舊到新；`meta.total` 可用來算最後一頁（畫面先載最新的一頁）。"""
    scope = await build_scope(session, current)
    conversation, _ = await visible_conversation(session, scope, conversation_id)
    base = select(Message).where(Message.conversation_id == conversation.id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.scalars(
        base.order_by(Message.created_at, Message.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    items = await serialize_messages(session, rows.all(), current.user.id)
    return SuccessResponse(data=items, meta={"page": page, "page_size": page_size, "total": total})


@router.post(
    "/conversations/{conversation_id}/messages",
    status_code=201,
    response_model=SuccessResponse[MessageData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def create_message(
    request: Request,
    conversation_id: uuid.UUID,
    payload: MessageCreate,
    current: WriteUser,
    session: SessionDep,
) -> SuccessResponse[MessageData]:
    """使用者發言（role=user）。附件必須是同一專案、還沒掛到其他訊息的。

    對話有等待回覆（waiting_user）的 AI 任務時，訊息視為回覆它（或用 `reply_to_task_id` 指定）：
    任務接著執行（見 `services/clarification.py`）。AI 執行中送出的其他訊息是補充，
    下一次執行時會納入上下文。
    """
    scope = await build_scope(session, current)
    conversation, project = await visible_conversation(session, scope, conversation_id)
    await ensure_writable(session, scope, project)
    if conversation.status == "archived":
        raise AppError(409, ErrorCode.CONFLICT, "已封存的對話不能再發言，請先取消封存")

    attachments = await claim_attachments(session, project, payload.attachment_ids)

    message = Message(
        conversation_id=conversation.id,
        role="user",
        author_id=current.user.id,
        content=payload.content,
        attachments=[str(a.id) for a in attachments],
    )
    session.add(message)
    await session.flush()
    for attachment in attachments:
        attachment.message_id = message.id
        attachment.conversation_id = conversation.id
    parent, events = await clarification.attach_reply(
        session, conversation, message, payload.reply_to_task_id
    )
    await session.flush()
    await session.refresh(message)
    conversation.last_message_at = message.created_at
    if parent is not None:
        data = (await serialize_messages(session, [message], current.user.id))[0]
        payload_json = data.model_dump(mode="json") | {"is_mine": False}
        events.insert(0, await clarification.message_event(session, parent, payload_json))
    await session.commit()
    await session.refresh(message)
    if parent is not None:
        # 依事件 id 推播（SSE 以 id 去重，順序要一致）
        await publish_events(request.app.state.redis.client, sorted(events, key=lambda e: e.id))
        await clarification.resume(request, session, parent.id)
    return SuccessResponse(data=(await serialize_messages(session, [message], current.user.id))[0])


# ---- 附件 ----


async def _save_upload(
    upload: UploadFile, destination: Path, max_bytes: int, too_large: str
) -> bytes:
    """分段讀取並寫檔；超過上限立刻停止並刪掉已寫的部分。回傳完整內容（供抽文字）。"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    buffer = bytearray()
    while chunk := await upload.read(_CHUNK):
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, too_large)
    data = bytes(buffer)
    await asyncio.to_thread(destination.write_bytes, data)
    return data


def _remove_quietly(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            continue


@router.post(
    "/projects/{project_id}/attachments",
    status_code=201,
    response_model=SuccessResponse[AttachmentData],
    responses=_errors(401, 403, 404, 409, 422),
)
async def upload_attachment(
    request: Request,
    project_id: uuid.UUID,
    current: WriteUser,
    session: SessionDep,
    audit: AuditDep,
    file: Annotated[UploadFile, File(description="要上傳的檔案（單檔 20 MB 內）")],
    conversation_id: Annotated[uuid.UUID | None, Form()] = None,
) -> SuccessResponse[AttachmentData]:
    """上傳附件；PDF／Word／Excel／純文字會抽出文字，圖片產生縮圖。送訊息時再用 id 掛上去。"""
    scope = await build_scope(session, current)
    project = await visible_project(session, scope, project_id)
    await ensure_writable(session, scope, project)
    if conversation_id is not None:
        _, owner_project = await visible_conversation(session, scope, conversation_id)
        if owner_project.id != project.id:
            raise not_found("找不到這段對話")

    filename = files.safe_filename(file.filename or "")
    try:
        mime = files.resolve_mime(filename, file.content_type)
    except files.AttachmentTypeError as exc:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from None

    settings = _settings(request)
    root = _attachment_root(request)
    file_id = uuid.uuid4()
    paths = files.storage_paths(root, file_id)
    thumbnail_abs = root / paths.thumbnail_relative
    try:
        data = await _save_upload(
            file, paths.absolute, settings.attachment_max_bytes, _too_large(request)
        )
        if not data:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "檔案是空的")
        files.check_signature(mime, data[:16])
        extracted = await asyncio.to_thread(files.extract_text, mime, data)
        thumbnail_path: str | None = None
        if mime in files.IMAGE_TYPES:
            thumbnail = await asyncio.to_thread(files.make_thumbnail, data)
            await asyncio.to_thread(thumbnail_abs.write_bytes, thumbnail)
            thumbnail_path = paths.thumbnail_relative
    except files.AttachmentTypeError as exc:
        _remove_quietly(paths.absolute, thumbnail_abs)
        raise AppError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from None
    except files.UnreadableFileError as exc:
        _remove_quietly(paths.absolute, thumbnail_abs)
        raise AppError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from None
    except BaseException:
        _remove_quietly(paths.absolute, thumbnail_abs)
        raise
    finally:
        await file.close()

    attachment = Attachment(
        id=file_id,
        project_id=project.id,
        conversation_id=conversation_id,
        filename=filename,
        mime=mime,
        size_bytes=len(data),
        storage_path=paths.relative,
        extracted_text=extracted,
        thumbnail_path=thumbnail_path,
        created_by=current.user.id,
        created_at=datetime.now(UTC),
    )
    session.add(attachment)
    try:
        await session.commit()
    except BaseException:
        _remove_quietly(paths.absolute, thumbnail_abs)
        raise
    await session.refresh(attachment)

    await audit.record(
        "attachment.upload",
        "attachment",
        attachment.id,
        {
            "project_id": project.id,
            "conversation_id": conversation_id,
            "filename": filename,
            "mime": mime,
            "size_bytes": attachment.size_bytes,
        },
    )
    return SuccessResponse(data=serialize_attachment(attachment))


def _stored_file(request: Request, relative: str) -> Path:
    try:
        path = files.resolve_stored(_attachment_root(request), relative)
    except ValueError:
        raise not_found("找不到附件檔案") from None
    if not os.path.isfile(path):
        raise not_found("附件檔案已不存在，請重新上傳")
    return path


@router.get(
    "/attachments/{attachment_id}",
    response_class=FileResponse,
    responses={
        200: {"description": "檔案內容（Content-Disposition 帶原檔名）"},
        **_errors(401, 403, 404),
    },
)
async def download_attachment(
    request: Request, attachment_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> FileResponse:
    scope = await build_scope(session, current)
    attachment = await visible_attachment(session, scope, attachment_id)
    path = _stored_file(request, attachment.storage_path)
    return FileResponse(
        path,
        media_type=attachment.mime,
        filename=attachment.filename,
        content_disposition_type="attachment",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )


@router.get(
    "/attachments/{attachment_id}/thumbnail",
    response_class=FileResponse,
    responses={200: {"description": "JPEG 縮圖"}, **_errors(401, 403, 404)},
)
async def attachment_thumbnail(
    request: Request, attachment_id: uuid.UUID, current: ReadUser, session: SessionDep
) -> FileResponse:
    scope = await build_scope(session, current)
    attachment = await visible_attachment(session, scope, attachment_id)
    if attachment.thumbnail_path is None:
        raise not_found("這個附件沒有縮圖")
    path = _stored_file(request, attachment.thumbnail_path)
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"},
    )
