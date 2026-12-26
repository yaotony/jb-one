"""收件人解析（P6-c，#63）：把「申請人／部門主管／指定角色／指定使用者」解析成使用者清單。

n8n 的「收件人解析」節點以內部簽章呼叫 `POST /automation/recipients/resolve`。規則：

- `applicant`：事件的 `actor_user_id`（觸發事件的人）。
- `department_manager`：申請人所屬部門的 `departments.manager_user_id`（ADR-0017）；沒有主管、
  主管停用或主管就是申請人時，沿 `parent_id` 往上找（同簽核的 `approvals/resolver.py`）。整條都
  找不到才退回 Department Admin（同樣由下往上、排除申請人），並在結果的 `fallbacks` 標示。
- `role`：`project:owner`／`project:member` ＝ 這個 Project 的 owner 成員
  （含 `projects.owner_id`）／一般成員；平台角色代碼（例：`it_admin`）＝ 這個 Project 的成員中
  具該角色者，**一個都沒有時退回全平台具該角色的人**（例如 IT Admin 通常不是專案成員）。
- `users`：指定的使用者 ID。
- `current_approver`：簽核引擎在 Phase 3 → 501。

只取 active 的使用者；多條規則解析出同一人只算一次（保留第一次出現的順序）。

每位收件人再做兩件事：
1. **管道**：請求的管道 ∩ 通知偏好（`notification_preferences`）；全部關閉 → 列在 `skipped`。
2. **payload 依可見性過濾**：收件人看得到這個 Project（ADR-0010，同 `project_scope` 的規則）→ 完整
   envelope；看不到 → 只留事件型別與 `project.name`（不給文件、任務等細節，也不給觸發者）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, IT_ADMIN, SYSTEM_ADMIN
from app.models import Department, Project, ProjectMember, Role, User, UserRole
from app.schemas.common import ErrorCode
from app.schemas.notifications import (
    CHANNELS,
    EventEnvelope,
    RecipientResolveRequest,
    RecipientResolveResult,
    RecipientRule,
    ResolvedRecipient,
    ResolveFallback,
    SkippedRecipient,
)
from app.services.department_tree import department_subtree_ids
from app.services.notification_preferences import effective_channels, load_preferences
from app.services.project_scope import MEMBER, OWNER

PROJECT_ROLE_PREFIX = "project:"
PROJECT_ROLES = {f"{PROJECT_ROLE_PREFIX}{OWNER}": OWNER, f"{PROJECT_ROLE_PREFIX}{MEMBER}": MEMBER}
_SEES_ALL_ROLES = frozenset({SYSTEM_ADMIN, IT_ADMIN, AUDITOR})
# 同簽核解析的上限（防資料有環）
_MAX_DEPARTMENT_DEPTH = 50
CURRENT_APPROVER_MESSAGE = "「目前簽核人」由簽核引擎提供，Phase 3 起才能使用"


def _invalid(loc: list[str | int], msg: str) -> AppError:
    return AppError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "請求資料驗證失敗",
        details=[{"loc": ["body", *loc], "msg": msg, "type": "value_error"}],
    )


def display_name(user: User) -> str:
    return user.username


def limited_payload(event: EventEnvelope, project_name: str | None) -> dict[str, Any]:
    """看不到 Project 的收件人：只留事件型別與 Project 名稱。"""
    return {
        "schema_version": event.schema_version,
        "event_id": str(event.event_id),
        "event_type": event.event_type,
        "occurred_at": event.occurred_at,
        "project_id": None if event.project_id is None else str(event.project_id),
        "actor_user_id": None,
        "data": {"project": {"name": project_name}},
    }


@dataclass(frozen=True)
class _UserRoles:
    roles: frozenset[str]


async def _roles_by_user(
    session: AsyncSession, user_ids: list[uuid.UUID]
) -> dict[uuid.UUID, frozenset[str]]:
    if not user_ids:
        return {}
    rows = await session.execute(
        select(UserRole.user_id, Role.code)
        .join(Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id.in_(user_ids))
    )
    result: dict[uuid.UUID, set[str]] = {user_id: set() for user_id in user_ids}
    for user_id, code in rows.all():
        result[user_id].add(code)
    return {user_id: frozenset(codes) for user_id, codes in result.items()}


async def project_visibility(
    session: AsyncSession, project: Project, users: list[User]
) -> dict[uuid.UUID, bool]:
    """每位使用者看不看得到這個 Project（與 `project_scope.visible_projects` 同一套規則）。"""
    user_ids = [user.id for user in users]
    roles = await _roles_by_user(session, user_ids)
    members = set(
        await session.scalars(
            select(ProjectMember.user_id).where(
                ProjectMember.project_id == project.id, ProjectMember.user_id.in_(user_ids)
            )
        )
    )
    result: dict[uuid.UUID, bool] = {}
    subtree_cache: dict[uuid.UUID, frozenset[uuid.UUID]] = {}
    for user in users:
        user_roles = roles.get(user.id, frozenset())
        visible = bool(user_roles & _SEES_ALL_ROLES) or user.id in members
        visible = visible or user.id == project.owner_id
        if not visible and DEPARTMENT_ADMIN in user_roles:
            if user.department_id not in subtree_cache:
                subtree_cache[user.department_id] = await department_subtree_ids(
                    session, user.department_id
                )
            visible = project.department_id in subtree_cache[user.department_id]
        result[user.id] = visible
    return result


class RecipientResolver:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _active_users(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, User]:
        if not user_ids:
            return {}
        rows = await self._session.scalars(
            select(User).where(User.id.in_(user_ids), User.status == "active")
        )
        return {user.id: user for user in rows.all()}

    async def _users_with_role(self, role_code: str) -> list[uuid.UUID]:
        rows = await self._session.scalars(
            select(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .join(User, User.id == UserRole.user_id)
            .where(Role.code == role_code, User.status == "active")
            .order_by(User.employee_no)
        )
        return list(rows.all())

    async def _project_members(self, project: Project, role: str | None) -> list[uuid.UUID]:
        stmt = (
            select(ProjectMember.user_id)
            .where(ProjectMember.project_id == project.id)
            .order_by(ProjectMember.created_at)
        )
        if role is not None:
            stmt = stmt.where(ProjectMember.role == role)
        ids = list((await self._session.scalars(stmt)).all())
        if role in (OWNER, None) and project.owner_id not in ids:
            ids.insert(0, project.owner_id)
        return ids

    async def _department_chain(
        self, department_id: uuid.UUID
    ) -> list[tuple[uuid.UUID, uuid.UUID | None]]:
        """由自己往上的（部門 id, 啟用中的主管 id 或 None）。"""
        chain: list[tuple[uuid.UUID, uuid.UUID | None]] = []
        seen: set[uuid.UUID] = set()
        current: uuid.UUID | None = department_id
        while current is not None and current not in seen and len(seen) < _MAX_DEPARTMENT_DEPTH:
            seen.add(current)
            result = await self._session.execute(
                select(Department.parent_id, User.id)
                .outerjoin(
                    User, (User.id == Department.manager_user_id) & (User.status == "active")
                )
                .where(Department.id == current)
            )
            row = result.first()
            if row is None:
                break
            parent_id, manager_id = row
            chain.append((current, manager_id))
            current = parent_id
        return chain

    async def _department_admins(
        self, department_id: uuid.UUID, applicant_id: uuid.UUID
    ) -> list[uuid.UUID]:
        rows = await self._session.scalars(
            select(User.id)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(
                Role.code == DEPARTMENT_ADMIN,
                User.department_id == department_id,
                User.status == "active",
                User.id != applicant_id,
            )
            .order_by(User.employee_no)
        )
        return list(rows.all())

    async def _department_managers(
        self, applicant_id: uuid.UUID | None
    ) -> tuple[list[uuid.UUID], bool]:
        """回傳（收件人, 是否退回 Department Admin）。"""
        if applicant_id is None:
            return [], False
        applicant = await self._session.get(User, applicant_id)
        if applicant is None:
            return [], False
        chain = await self._department_chain(applicant.department_id)
        for _, manager_id in chain:
            if manager_id is not None and manager_id != applicant_id:
                return [manager_id], False
        for department_id, _ in chain:
            admins = await self._department_admins(department_id, applicant_id)
            if admins:
                return admins, True
        return [], True

    async def _resolve_rule(
        self,
        index: int,
        rule: RecipientRule,
        project: Project,
        event: EventEnvelope,
        fallbacks: list[ResolveFallback],
    ) -> list[uuid.UUID]:
        if rule.type == "applicant":
            return [] if event.actor_user_id is None else [event.actor_user_id]
        if rule.type == "department_manager":
            managers, used_fallback = await self._department_managers(event.actor_user_id)
            if used_fallback:
                fallbacks.append(ResolveFallback(rule_index=index, reason="no_department_manager"))
            return managers
        if rule.type == "users":
            if not rule.user_ids:
                raise _invalid(["rules", index, "user_ids"], "指定使用者規則需要 user_ids")
            return list(rule.user_ids)
        # role
        if not rule.role_code:
            raise _invalid(["rules", index, "role_code"], "指定角色規則需要 role_code")
        if rule.role_code in PROJECT_ROLES:
            return await self._project_members(project, PROJECT_ROLES[rule.role_code])
        exists = await self._session.scalar(select(Role.id).where(Role.code == rule.role_code))
        if exists is None:
            raise _invalid(["rules", index, "role_code"], f"找不到角色 {rule.role_code}")
        holders = await self._users_with_role(rule.role_code)
        members = set(await self._project_members(project, None))
        in_project = [user_id for user_id in holders if user_id in members]
        return in_project or holders

    async def resolve(self, request: RecipientResolveRequest) -> RecipientResolveResult:
        if any(rule.type == "current_approver" for rule in request.rules):
            raise AppError(501, ErrorCode.NOT_IMPLEMENTED, CURRENT_APPROVER_MESSAGE)
        event = request.event
        if event.project_id is not None and event.project_id != request.project_id:
            raise _invalid(["event", "project_id"], "事件的 project_id 與請求的 project_id 不一致")
        project = await self._session.get(Project, request.project_id)
        if project is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個專案")

        ordered: list[uuid.UUID] = []
        fallbacks: list[ResolveFallback] = []
        for index, rule in enumerate(request.rules):
            for user_id in await self._resolve_rule(index, rule, project, event, fallbacks):
                if user_id not in ordered:
                    ordered.append(user_id)

        users = await self._active_users(ordered)
        skipped = [
            SkippedRecipient(user_id=user_id, reason="inactive_or_missing")
            for user_id in ordered
            if user_id not in users
        ]
        active = [users[user_id] for user_id in ordered if user_id in users]
        preferences = await load_preferences(self._session, [user.id for user in active])
        visibility = await project_visibility(self._session, project, active)
        requested = list(dict.fromkeys(request.channels or CHANNELS))
        full_payload = event.as_payload()

        recipients: list[ResolvedRecipient] = []
        for user in active:
            channels = effective_channels(
                preferences.get(user.id, []),
                project_id=project.id,
                event_type=event.event_type,
                channels=requested,
            )
            if not channels:
                skipped.append(SkippedRecipient(user_id=user.id, reason="channels_disabled"))
                continue
            sees = visibility.get(user.id, False)
            recipients.append(
                ResolvedRecipient(
                    user_id=user.id,
                    display_name=display_name(user),
                    email=user.email,
                    channels=channels,
                    visibility="full" if sees else "limited",
                    payload=full_payload if sees else limited_payload(event, project.name),
                )
            )
        return RecipientResolveResult(recipients=recipients, skipped=skipped, fallbacks=fallbacks)
