"""知識庫檢索（P6-f，#70）：api 的 `POST /knowledge/search` 與之後 agent-engine 的檢索工具共用。

    principal = await principal_for_user(session, user_id)  # 或 principal_from_current(current)
    hits = await search_knowledge(session, gateway=gateway, settings=settings,
                                  query="差旅住宿上限", user=principal, project_id=..., limit=8)

- 查詢句先經 `AIGateway.embed(..., input_type="query")`（同一套遮罩，寫 `llm_calls`）。
- 範圍在 SQL 層過濾（ADR-0010 精神延伸），不是取回再過濾：
  文件啟用中、有可檢索的段落版本（`indexed_version`，新版處理期間仍用舊版）、`cloud_allowed`、
  分級不在目前的「不送雲端」清單，且部門為全公司（NULL）或使用者部門含下層；
  System Admin、IT Admin 看全部。
- cosine 距離排序（HNSW；`hnsw.iterative_scan = strict_order` 讓過濾後仍湊得到 limit 筆）。
- `min_score` 給 Agent 用：低於門檻的段落在 SQL 層就不取回，不算命中、不累加統計。
- 命中的文件 `hit_count + 1`、`last_hit_at = now()`（每次檢索每份文件最多 +1，一次批次 UPDATE）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import Float, and_, bindparam, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.config import KnowledgeSettings
from app.core.permissions import IT_ADMIN, SYSTEM_ADMIN
from app.models import KnowledgeChunk, KnowledgeDocument, User
from app.models.knowledge import Vector
from app.services.department_tree import department_subtree_ids
from app.services.identity import load_role_codes
from jb_one_llm import AIGateway, RequestMetadata

# 不受部門限制的角色（檢索與管理相同）；Auditor 不在內：檢索結果是給人或 Agent 用的內容，
# 不是稽核用的後設資料，依一般使用者規則只看本部門與全公司。
KNOWLEDGE_UNRESTRICTED_ROLES: frozenset[str] = frozenset({SYSTEM_ADMIN, IT_ADMIN})


@dataclass(frozen=True)
class SearchPrincipal:
    """代表誰在檢索（人或 Agent 代使用者）。"""

    user_id: uuid.UUID
    department_id: uuid.UUID
    roles: frozenset[str]

    @property
    def unrestricted(self) -> bool:
        return bool(KNOWLEDGE_UNRESTRICTED_ROLES & self.roles)


@dataclass(frozen=True)
class KnowledgeHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    document_version: int
    ordinal: int
    content: str
    score: float
    classification: str
    department_id: uuid.UUID | None


def principal_from_current(current: CurrentUser) -> SearchPrincipal:
    return SearchPrincipal(current.user.id, current.user.department_id, frozenset(current.roles))


async def principal_for_user(session: AsyncSession, user_id: uuid.UUID) -> SearchPrincipal | None:
    """Agent 代使用者檢索時用；使用者不存在或已停用回 None。"""
    user = await session.get(User, user_id)
    if user is None or user.status != "active":
        return None
    roles = await load_role_codes(session, user.id)
    return SearchPrincipal(user.id, user.department_id, frozenset(roles))


async def visible_department_ids(
    session: AsyncSession, principal: SearchPrincipal
) -> frozenset[uuid.UUID] | None:
    """None＝不受限；否則為使用者部門含下層（全公司文件另外放行）。"""
    if principal.unrestricted:
        return None
    return await department_subtree_ids(session, principal.department_id)


async def search_knowledge(
    session: AsyncSession,
    *,
    gateway: AIGateway,
    settings: KnowledgeSettings,
    query: str,
    user: SearchPrincipal,
    project_id: uuid.UUID | None = None,
    limit: int = 8,
    agent_code: str | None = None,
    task_id: uuid.UUID | None = None,
    min_score: float | None = None,
) -> list[KnowledgeHit]:
    limit = max(1, min(limit, settings.knowledge_search_max_limit))
    embedded = await gateway.embed(
        [query],
        metadata=RequestMetadata(
            user_id=user.user_id, project_id=project_id, agent_code=agent_code, task_id=task_id
        ),
        input_type="query",
    )
    query_vector = embedded.vectors[0]

    departments = await visible_department_ids(session, user)
    distance = KnowledgeChunk.embedding.op("<=>", return_type=Float())(
        bindparam("query_vector", query_vector, type_=Vector())
    )
    conditions = [
        KnowledgeDocument.status == "active",
        KnowledgeDocument.cloud_allowed.is_(True),
        KnowledgeDocument.indexed_version.is_not(None),
        KnowledgeChunk.document_version == KnowledgeDocument.indexed_version,
    ]
    if min_score is not None and min_score > 0:
        conditions.append(distance <= 1.0 - min_score)
    blocked = sorted(settings.cloud_blocked_classifications)
    if blocked:
        conditions.append(KnowledgeDocument.classification.not_in(blocked))
    if departments is not None:
        conditions.append(
            or_(
                KnowledgeDocument.department_id.is_(None),
                KnowledgeDocument.department_id.in_(departments),
            )
        )
    stmt = (
        select(
            KnowledgeChunk.id,
            KnowledgeChunk.document_id,
            KnowledgeChunk.document_version,
            KnowledgeChunk.ordinal,
            KnowledgeChunk.content,
            KnowledgeDocument.title,
            KnowledgeDocument.classification,
            KnowledgeDocument.department_id,
            distance.label("distance"),
        )
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(and_(*conditions))
        .order_by(distance)
        .limit(limit)
    )
    # 過濾條件多時 HNSW 預設可能湊不滿 limit 筆；pgvector 0.8+ 的 iterative scan 會繼續掃
    await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    rows = (await session.execute(stmt)).all()
    hits = [
        KnowledgeHit(
            chunk_id=row.id,
            document_id=row.document_id,
            document_title=row.title,
            document_version=row.document_version,
            ordinal=row.ordinal,
            content=row.content,
            score=round(1.0 - float(row.distance), 6),
            classification=row.classification,
            department_id=row.department_id,
        )
        for row in rows
    ]
    document_ids = sorted({hit.document_id for hit in hits})
    if document_ids:
        await session.execute(
            update(KnowledgeDocument)
            .where(KnowledgeDocument.id.in_(document_ids))
            .values(
                hit_count=KnowledgeDocument.hit_count + 1,
                last_hit_at=func.now(),
                # 命中統計不算文件修改
                updated_at=KnowledgeDocument.updated_at,
            )
        )
    await session.commit()
    return hits
