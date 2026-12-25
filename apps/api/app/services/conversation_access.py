"""對話／附件的權限：一律回到所屬 Project 判斷（ADR-0010）。

| 情況 | 結果 |
|---|---|
| 沒有 `conversations.read`／`conversations.write` | 403（`require_permissions`） |
| 看不到所屬 Project（或資源不存在） | 404，不洩漏是否存在 |
| 看得到但不能寫（例如 Auditor、非成員的旁觀者） | 403 |
| 專案已封存 | 寫入 409 |

「能寫專案內容」＝專案成員（owner 或 member），或管理者（System Admin、IT Admin、
本部門樹內的 Department Admin）。這和「能改專案設定」（只有 owner 與管理者）不同。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import Attachment, Conversation, Message, Project, User
from app.schemas.common import ErrorCode
from app.schemas.conversation import (
    EXCERPT_LENGTH,
    AttachmentData,
    ConversationData,
    MessageData,
)
from app.schemas.project import UserRef
from app.services.project_scope import (
    ARCHIVED,
    ProjectScope,
    membership_roles,
    visible_projects,
)

_PROJECT_NOT_FOUND = "找不到這個專案"
_CONVERSATION_NOT_FOUND = "找不到這段對話"
_ATTACHMENT_NOT_FOUND = "找不到這個附件"
_READ_ONLY = "你對這個專案只有檢視權限，不能發言或上傳附件"


def not_found(message: str) -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, message)


async def visible_project(
    session: AsyncSession, scope: ProjectScope, project_id: uuid.UUID
) -> Project:
    project = await session.scalar(visible_projects(scope).where(Project.id == project_id))
    if project is None:
        raise not_found(_PROJECT_NOT_FOUND)
    return project


async def can_write_content(session: AsyncSession, scope: ProjectScope, project: Project) -> bool:
    role = (await membership_roles(session, scope.user_id, [project.id])).get(project.id)
    return role is not None or scope.can_write_in_department(project.department_id)


async def ensure_writable(session: AsyncSession, scope: ProjectScope, project: Project) -> None:
    """看得到但不能寫回 403；專案已封存回 409。"""
    if not await can_write_content(session, scope, project):
        raise AppError(403, ErrorCode.FORBIDDEN, _READ_ONLY)
    if project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能新增對話、訊息或附件")


async def visible_conversation(
    session: AsyncSession, scope: ProjectScope, conversation_id: uuid.UUID
) -> tuple[Conversation, Project]:
    row = (
        await session.execute(
            select(Conversation, Project)
            .join(Project, Project.id == Conversation.project_id)
            .where(
                Conversation.id == conversation_id,
                Project.id.in_(visible_projects(scope).with_only_columns(Project.id)),
            )
        )
    ).first()
    if row is None:
        raise not_found(_CONVERSATION_NOT_FOUND)
    return row[0], row[1]


async def visible_attachment(
    session: AsyncSession, scope: ProjectScope, attachment_id: uuid.UUID
) -> Attachment:
    attachment = await session.scalar(
        select(Attachment).where(
            Attachment.id == attachment_id,
            Attachment.project_id.in_(visible_projects(scope).with_only_columns(Project.id)),
        )
    )
    if attachment is None:
        raise not_found(_ATTACHMENT_NOT_FOUND)
    return attachment


async def claim_attachments(
    session: AsyncSession, project: Project, attachment_ids: Sequence[uuid.UUID]
) -> list[Attachment]:
    """鎖定並檢查要掛到新訊息的附件：同一專案、還沒掛到其他訊息。不合格回 422。"""
    if not attachment_ids:
        return []
    rows = await session.scalars(
        select(Attachment).where(Attachment.id.in_(list(attachment_ids))).with_for_update()
    )
    found = {row.id: row for row in rows}
    attachments: list[Attachment] = []
    for attachment_id in attachment_ids:
        attachment = found.get(attachment_id)
        if attachment is None or attachment.project_id != project.id:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "附件不存在或不屬於這個專案")
        if attachment.message_id is not None:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "附件已經用在其他訊息")
        attachments.append(attachment)
    return attachments


# ---- 序列化 ----


async def _user_refs(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, UserRef]:
    if not user_ids:
        return {}
    rows = await session.scalars(select(User).where(User.id.in_(user_ids)))
    return {
        user.id: UserRef(id=user.id, employee_no=user.employee_no, username=user.username)
        for user in rows
    }


async def serialize_conversations(
    session: AsyncSession, conversations: Sequence[Conversation]
) -> list[ConversationData]:
    if not conversations:
        return []
    ids = [c.id for c in conversations]
    count_rows = await session.execute(
        select(Message.conversation_id, func.count())
        .where(Message.conversation_id.in_(ids))
        .group_by(Message.conversation_id)
    )
    counts = {conversation_id: total for conversation_id, total in count_rows.all()}
    users = await _user_refs(session, {c.created_by for c in conversations})
    return [
        ConversationData(
            id=c.id,
            project_id=c.project_id,
            title=c.title,
            status=c.status,
            created_by=users[c.created_by],
            last_message_at=c.last_message_at,
            message_count=counts.get(c.id, 0),
            created_at=c.created_at,
            updated_at=c.updated_at,
        )
        for c in conversations
    ]


def serialize_attachment(attachment: Attachment) -> AttachmentData:
    text = attachment.extracted_text
    return AttachmentData(
        id=attachment.id,
        project_id=attachment.project_id,
        conversation_id=attachment.conversation_id,
        message_id=attachment.message_id,
        filename=attachment.filename,
        mime=attachment.mime,
        size_bytes=attachment.size_bytes,
        has_text=bool(text),
        excerpt=text[:EXCERPT_LENGTH] if text else None,
        has_thumbnail=attachment.thumbnail_path is not None,
        created_by=attachment.created_by,
        created_at=attachment.created_at,
    )


async def serialize_messages(
    session: AsyncSession, messages: Sequence[Message], current_user_id: uuid.UUID
) -> list[MessageData]:
    if not messages:
        return []
    attachment_ids = {
        uuid.UUID(str(item)) for message in messages for item in (message.attachments or [])
    }
    attachments: dict[uuid.UUID, Attachment] = {}
    if attachment_ids:
        rows = await session.scalars(select(Attachment).where(Attachment.id.in_(attachment_ids)))
        attachments = {row.id: row for row in rows}
    users = await _user_refs(session, {m.author_id for m in messages if m.author_id is not None})

    result: list[MessageData] = []
    for message in messages:
        ordered = [uuid.UUID(str(item)) for item in (message.attachments or [])]
        result.append(
            MessageData(
                id=message.id,
                conversation_id=message.conversation_id,
                role=message.role,
                agent_code=message.agent_code,
                author=users.get(message.author_id) if message.author_id else None,
                is_mine=message.author_id == current_user_id,
                content=message.content,
                attachments=[
                    serialize_attachment(attachments[i]) for i in ordered if i in attachments
                ],
                task_id=message.task_id,
                created_at=message.created_at,
            )
        )
    return result
