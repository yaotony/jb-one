"""專案上下文（#28）：AI 專案摘要（`project_context`）與組裝上下文用的文件。

api（`GET/POST /projects/{id}/context`）與 worker（`DbAgentRuntime`）共用：

- 各 document_type 取「已確認版，沒有就最新版」（Phase 3 也只讀已確認版）。
- 本對話最新一版的需求文件（修改指令的「上一版」；不含服務合約）。
- 摘要以 upsert 寫入（每個專案一筆）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AiContextSettings
from app.models import Conversation, Message, ProjectContext, Specification
from app.models import User as UserModel
from jb_one_agents.agents import (
    REQUIREMENT_DOCUMENTS,
    ContextDocument,
    ContextLimits,
    ConversationMessage,
)


def context_limits(settings: AiContextSettings) -> ContextLimits:
    return ContextLimits(
        max_messages=settings.ai_context_max_messages,
        max_tokens=settings.ai_context_max_tokens,
        summary_max_tokens=settings.ai_context_summary_max_tokens,
    )


def to_context_document(spec: Specification) -> ContextDocument:
    return ContextDocument(
        id=spec.id,
        document_type=spec.document_type,
        version=spec.version,
        status=spec.status,
        content=spec.content,
        structured=spec.structured,
    )


async def get_project_context(
    session: AsyncSession, project_id: uuid.UUID
) -> ProjectContext | None:
    return await session.scalar(
        select(ProjectContext).where(ProjectContext.project_id == project_id)
    )


async def context_specifications(
    session: AsyncSession, project_id: uuid.UUID
) -> list[Specification]:
    """每個 document_type 一份：已確認版優先，沒有就最新建立的版本。"""
    rows = await session.scalars(
        select(Specification)
        .where(Specification.project_id == project_id)
        .distinct(Specification.document_type)
        .order_by(
            Specification.document_type,
            (Specification.status == "confirmed").desc(),
            Specification.created_at.desc(),
            Specification.version.desc(),
        )
    )
    return list(rows)


async def latest_conversation_specifications(
    session: AsyncSession, conversation_id: uuid.UUID
) -> list[Specification]:
    """本對話最新一版的需求文件（六份共用版本號；沒有就空清單）。

    服務合約（#52）的版本號自己遞增，不算在這裡（由 Architect Agent 另外讀）。
    """
    types = list(REQUIREMENT_DOCUMENTS)
    newest = (
        select(func.max(Specification.version))
        .where(
            Specification.conversation_id == conversation_id,
            Specification.document_type.in_(types),
        )
        .scalar_subquery()
    )
    rows = await session.scalars(
        select(Specification)
        .where(
            Specification.conversation_id == conversation_id,
            Specification.document_type.in_(types),
            Specification.version == newest,
        )
        .order_by(Specification.document_type)
    )
    return list(rows)


async def recent_project_messages(
    session: AsyncSession, project_id: uuid.UUID, limit: int
) -> list[ConversationMessage]:
    """專案內（未封存對話）最近的訊息，舊到新；手動重新整理摘要時用。"""
    rows = (
        await session.execute(
            select(Message, UserModel.username)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .outerjoin(UserModel, UserModel.id == Message.author_id)
            .where(Conversation.project_id == project_id, Conversation.status != "archived")
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
    ).all()
    return [
        ConversationMessage(
            role=message.role,  # type: ignore[arg-type]
            content=message.content,
            author=username,
        )
        for message, username in reversed(rows)
    ]


async def save_summary(
    session: AsyncSession,
    project_id: uuid.UUID,
    summary: str,
    token_estimate: int,
    *,
    source_task_id: uuid.UUID | None,
    updated_by: uuid.UUID | None,
) -> None:
    """寫入或更新專案摘要（呼叫端 commit）。"""
    values = {
        "summary": summary,
        "token_estimate": token_estimate,
        "source_task_id": source_task_id,
        "updated_by": updated_by,
    }
    statement = insert(ProjectContext).values(project_id=project_id, **values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[ProjectContext.project_id], set_={**values, "updated_at": func.now()}
        )
    )


def exclude(documents: Sequence[Specification], ids: set[uuid.UUID]) -> list[Specification]:
    return [d for d in documents if d.id not in ids]
