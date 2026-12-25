"""稽核紀錄查詢（只讀）。

範圍規則：
- System Admin、IT Admin、Auditor（`DepartmentScope.unrestricted`）：看全部，含系統事件
  （`user_id` 為 null，例如查無此帳號的登入失敗）。
- 其他持有 `audit_logs.read` 的角色（Department Admin 或自訂角色）：只看操作者屬於
  自己部門樹的紀錄；系統事件看不到。指定範圍外的 `user_id` 篩選會得到空結果（不洩漏
  該使用者是否存在）。
- 回應的 `details` 再過一次 `sanitize_details`，即使舊資料不是經過 recorder 寫入也不會
  把密碼、token、cookie 值回給前端。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.models import AuditLog, User
from app.schemas.audit import AuditActor, AuditLogItem
from app.services.audit import sanitize_details
from app.services.scope import DepartmentScope

SORT_COLUMNS: dict[str, InstrumentedAttribute[Any]] = {
    "created_at": AuditLog.created_at,
    "action": AuditLog.action,
    "resource_type": AuditLog.resource_type,
}


@dataclass(frozen=True)
class AuditQuery:
    page: int
    page_size: int
    sort: str = "created_at"
    descending: bool = True
    created_from: datetime | None = None
    created_to: datetime | None = None
    user_id: uuid.UUID | None = None
    action_prefix: str | None = None
    resource_type: str | None = None
    request_id: str | None = None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class AuditQueryService:
    def __init__(self, session: AsyncSession, scope: DepartmentScope) -> None:
        self._session = session
        self._scope = scope

    def _scope_filter(self) -> list[ColumnElement[bool]]:
        department_ids = self._scope.department_ids
        if department_ids is None:
            return []
        in_scope = select(User.id).where(User.department_id.in_(department_ids))
        return [AuditLog.user_id.in_(in_scope)]

    def _filters(self, query: AuditQuery) -> list[ColumnElement[bool]]:
        clauses = self._scope_filter()
        if query.created_from is not None:
            clauses.append(AuditLog.created_at >= _aware(query.created_from))
        if query.created_to is not None:
            clauses.append(AuditLog.created_at <= _aware(query.created_to))
        if query.user_id is not None:
            clauses.append(AuditLog.user_id == query.user_id)
        if query.action_prefix:
            clauses.append(AuditLog.action.startswith(query.action_prefix, autoescape=True))
        if query.resource_type:
            clauses.append(AuditLog.resource_type == query.resource_type)
        if query.request_id:
            clauses.append(AuditLog.request_id == query.request_id)
        return clauses

    async def list_logs(self, query: AuditQuery) -> tuple[list[AuditLogItem], int]:
        clauses = self._filters(query)
        total = (
            await self._session.scalar(select(func.count()).select_from(AuditLog).where(*clauses))
        ) or 0
        column = SORT_COLUMNS[query.sort]
        order = column.desc() if query.descending else column.asc()
        tie_break = AuditLog.id.desc() if query.descending else AuditLog.id.asc()
        statement = (
            select(AuditLog, User)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(*clauses)
            .order_by(order, tie_break)
            .offset((query.page - 1) * query.page_size)
            .limit(query.page_size)
        )
        rows = (await self._session.execute(statement)).all()
        return [_to_item(log, actor) for log, actor in rows], total

    async def list_actions(self) -> list[str]:
        # 用位元組順序（COLLATE "C"）排序：資料庫預設定序（例如 en_US.utf8）比較時會忽略 `.`、`_`，
        # 讓 `project_context.refresh` 排在 `project.create` 前面，和程式裡的字串排序不一致。
        action = AuditLog.action.collate("C")
        statement = select(action).where(*self._scope_filter()).distinct().order_by(action)
        return list((await self._session.scalars(statement)).all())


def _to_item(log: AuditLog, actor: User | None) -> AuditLogItem:
    return AuditLogItem(
        id=log.id,
        created_at=log.created_at,
        user=None
        if actor is None
        else AuditActor(id=actor.id, username=actor.username, employee_no=actor.employee_no),
        action=log.action,
        resource_type=log.resource_type,
        resource_id=log.resource_id,
        ip=None if log.ip is None else str(log.ip),
        request_id=log.request_id,
        details=sanitize_details(log.details),
    )
