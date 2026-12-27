"""身分與部門解析的介面（P5-b1 #75）：請求處理管線只透過這裡取得使用者、部門樹、部門主管、
應用角色與名錄。

兩個實作，共用同一套處理管線（路由、驗證、應用角色解析、資料列範圍、簽核）：

- `PlatformIdentity`：平台資料（`users`、`departments`、`app_role_assignments` 等），用
  `runtime_engine.connect()` 開的連線查（不在應用角色之內，見 `records.directory`）。
- `FixtureIdentity`：QA 模式的身分夾具（`contracts.QaFixtures`），完全不讀平台表；合成使用者的 id
  是 `uuid5(run_id, key)`、部門是 `uuid5(run_id, "department:" + key)`。

用法：`async with ctx.identity.session() as ident: await ident.user_names(ids)`。平台實作的
一個 session 是一條連線；夾具實作的 session 就是它自己。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Collection
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from jb_one_dsl import ApplicationDsl
from jb_one_runtime import identity as platform_identity
from jb_one_runtime.contracts import QaFixtures, synthetic_department_id, synthetic_user_id
from jb_one_runtime.identity import DepartmentRef, RoleRef
from jb_one_runtime.records import directory
from jb_one_runtime.records.directory import DepartmentNode, UserBrief, UserProfile


class IdentityReader(Protocol):
    """一個 session 內可以呼叫的查詢（全部唯讀）。"""

    async def resolve_app_roles(
        self, *, application_id: uuid.UUID, user_id: uuid.UUID, dsl: ApplicationDsl
    ) -> list[RoleRef] | None:
        """使用者在這個應用的角色（依 DSL `roles` 順序）；使用者不存在或停用回 None。"""
        ...

    async def user_profile(self, user_id: uuid.UUID) -> UserProfile | None: ...

    async def department_tree_ids(self, department_id: uuid.UUID) -> list[uuid.UUID]: ...

    async def user_names(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]: ...

    async def user_briefs(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, UserBrief]: ...

    async def department_names(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]: ...

    async def active_user_ids(self, ids: Collection[uuid.UUID]) -> set[uuid.UUID]: ...

    async def existing_department_ids(self, ids: Collection[uuid.UUID]) -> set[uuid.UUID]: ...

    async def search_users(
        self, *, q: str | None, department_id: uuid.UUID | None, limit: int
    ) -> list[dict[str, Any]]: ...

    async def list_departments(self) -> list[dict[str, Any]]: ...

    async def role_member_ids(
        self, *, dsl: ApplicationDsl, application_id: uuid.UUID, role: str, limit: int
    ) -> list[uuid.UUID]:
        """擁有這個應用角色的啟用中使用者（`default` 角色＝全部啟用中的使用者）。"""
        ...

    async def department_node(self, department_id: uuid.UUID) -> DepartmentNode | None: ...

    async def is_active_user(self, user_id: uuid.UUID) -> bool: ...

    async def active_user_by_employee_no(self, employee_no: str) -> uuid.UUID | None: ...


class IdentitySource(Protocol):
    def session(self) -> AbstractAsyncContextManager[IdentityReader]: ...


# ---- 平台資料 ----


class PlatformIdentityReader:
    """平台資料實作：每個方法都在同一條 `runtime` 連線上查。"""

    def __init__(self, conn: AsyncConnection) -> None:
        self._conn = conn

    async def resolve_app_roles(
        self, *, application_id: uuid.UUID, user_id: uuid.UUID, dsl: ApplicationDsl
    ) -> list[RoleRef] | None:
        return await platform_identity.resolve_app_roles(
            self._conn, application_id=application_id, user_id=user_id, dsl=dsl
        )

    async def user_profile(self, user_id: uuid.UUID) -> UserProfile | None:
        return await directory.user_profile(self._conn, user_id)

    async def department_tree_ids(self, department_id: uuid.UUID) -> list[uuid.UUID]:
        return await directory.department_tree_ids(self._conn, department_id)

    async def user_names(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        return await directory.user_names(self._conn, ids)

    async def user_briefs(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, UserBrief]:
        return await directory.user_briefs(self._conn, ids)

    async def department_names(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        return await directory.department_names(self._conn, ids)

    async def active_user_ids(self, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        return await directory.active_user_ids(self._conn, ids)

    async def existing_department_ids(self, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        return await directory.existing_department_ids(self._conn, ids)

    async def search_users(
        self, *, q: str | None, department_id: uuid.UUID | None, limit: int
    ) -> list[dict[str, Any]]:
        return await directory.search_users(
            self._conn, q=q, department_id=department_id, limit=limit
        )

    async def list_departments(self) -> list[dict[str, Any]]:
        return await directory.list_departments(self._conn)

    async def role_member_ids(
        self, *, dsl: ApplicationDsl, application_id: uuid.UUID, role: str, limit: int
    ) -> list[uuid.UUID]:
        declared = next((r for r in dsl.roles if r.code == role), None)
        if declared is not None and declared.default:
            return await directory.all_active_user_ids(self._conn, limit)
        return await directory.role_member_ids(self._conn, application_id, role, limit)

    async def department_node(self, department_id: uuid.UUID) -> DepartmentNode | None:
        return await directory.department_node(self._conn, department_id)

    async def is_active_user(self, user_id: uuid.UUID) -> bool:
        return await directory.is_active_user(self._conn, user_id)

    async def active_user_by_employee_no(self, employee_no: str) -> uuid.UUID | None:
        return await directory.active_user_by_employee_no(self._conn, employee_no)


class PlatformIdentity:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[IdentityReader]:
        async with self._engine.connect() as conn:
            yield PlatformIdentityReader(conn)

    def session(self) -> AbstractAsyncContextManager[IdentityReader]:
        return self._session()


# ---- QA 身分夾具 ----


@dataclass(frozen=True)
class _FixtureUser:
    id: uuid.UUID
    key: str
    name: str
    department_id: uuid.UUID
    roles: frozenset[str]
    active: bool
    employee_no: str


@dataclass(frozen=True)
class _FixtureDepartment:
    id: uuid.UUID
    key: str
    name: str
    parent_id: uuid.UUID | None
    manager_user_id: uuid.UUID | None


@dataclass(frozen=True)
class _DepartmentRow:
    """給 `directory.order_departments` 用的列（屬性名稱同平台的 departments）。"""

    id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str
    code: str


class FixtureIdentity:
    """QA 模式：使用者、部門樹、部門主管、應用角色與名錄全部來自身分夾具，不讀平台表。"""

    def __init__(self, run_id: uuid.UUID, fixtures: QaFixtures) -> None:
        self.run_id = run_id
        dept_ids = {d.key: synthetic_department_id(run_id, d.key) for d in fixtures.departments}
        user_ids = {u.key: synthetic_user_id(run_id, u.key) for u in fixtures.users}
        self._departments: dict[uuid.UUID, _FixtureDepartment] = {
            dept_ids[d.key]: _FixtureDepartment(
                id=dept_ids[d.key],
                key=d.key,
                name=d.name or d.key,
                parent_id=dept_ids[d.parent_key] if d.parent_key else None,
                manager_user_id=user_ids[d.manager_user_key] if d.manager_user_key else None,
            )
            for d in fixtures.departments
        }
        self._users: dict[uuid.UUID, _FixtureUser] = {
            user_ids[u.key]: _FixtureUser(
                id=user_ids[u.key],
                key=u.key,
                name=u.name or u.key,
                department_id=dept_ids[u.department_key],
                roles=frozenset(u.app_roles),
                active=u.active,
                employee_no=u.employee_no or u.key,
            )
            for u in fixtures.users
        }
        self._by_key = {user.key: user for user in self._users.values()}
        self._by_employee_no = {user.employee_no: user for user in self._users.values()}

    def user_id(self, key: str) -> uuid.UUID | None:
        user = self._by_key.get(key)
        return None if user is None else user.id

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[IdentityReader]:
        yield self

    def session(self) -> AbstractAsyncContextManager[IdentityReader]:
        return self._session()

    def _sorted_active(self) -> list[_FixtureUser]:
        return sorted(
            (u for u in self._users.values() if u.active), key=lambda u: (u.name, str(u.id))
        )

    async def resolve_app_roles(
        self, *, application_id: uuid.UUID, user_id: uuid.UUID, dsl: ApplicationDsl
    ) -> list[RoleRef] | None:
        user = self._users.get(user_id)
        if user is None or not user.active:
            return None
        return [
            RoleRef(code=role.code, name=role.name)
            for role in dsl.roles
            if role.default or role.code in user.roles
        ]

    async def user_profile(self, user_id: uuid.UUID) -> UserProfile | None:
        user = self._users.get(user_id)
        if user is None:
            return None
        department = self._departments.get(user.department_id)
        ref = None if department is None else DepartmentRef(id=department.id, name=department.name)
        return UserProfile(user.name, user.department_id, ref)

    async def department_tree_ids(self, department_id: uuid.UUID) -> list[uuid.UUID]:
        result: list[uuid.UUID] = []
        stack = [department_id]
        seen: set[uuid.UUID] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            result.append(current)
            stack.extend(d.id for d in self._departments.values() if d.parent_id == current)
        return result

    async def user_names(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        return {i: self._users[i].name for i in ids if i in self._users}

    async def user_briefs(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, UserBrief]:
        return {
            i: UserBrief(self._users[i].name, self._users[i].active)
            for i in ids
            if i in self._users
        }

    async def department_names(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        return {i: self._departments[i].name for i in ids if i in self._departments}

    async def active_user_ids(self, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        return {i for i in ids if i in self._users and self._users[i].active}

    async def existing_department_ids(self, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        return {i for i in ids if i in self._departments}

    async def search_users(
        self, *, q: str | None, department_id: uuid.UUID | None, limit: int
    ) -> list[dict[str, Any]]:
        keyword = (q or "").lower()
        found: list[dict[str, Any]] = []
        for user in self._sorted_active():
            if (
                keyword
                and keyword not in user.name.lower()
                and keyword not in user.employee_no.lower()
            ):
                continue
            if department_id is not None and user.department_id != department_id:
                continue
            department = self._departments[user.department_id]
            found.append(
                {
                    "id": str(user.id),
                    "name": user.name,
                    "employee_no": user.employee_no,
                    "department": {"id": str(department.id), "name": department.name},
                }
            )
            if len(found) >= limit:
                break
        return found

    async def list_departments(self) -> list[dict[str, Any]]:
        return directory.order_departments(
            [_DepartmentRow(d.id, d.parent_id, d.name, d.key) for d in self._departments.values()]
        )

    async def role_member_ids(
        self, *, dsl: ApplicationDsl, application_id: uuid.UUID, role: str, limit: int
    ) -> list[uuid.UUID]:
        declared = next((r for r in dsl.roles if r.code == role), None)
        everyone = declared is not None and declared.default
        members = [u.id for u in self._sorted_active() if everyone or role in u.roles]
        return members[:limit]

    async def department_node(self, department_id: uuid.UUID) -> DepartmentNode | None:
        department = self._departments.get(department_id)
        if department is None:
            return None
        return DepartmentNode(department.parent_id, department.manager_user_id)

    async def is_active_user(self, user_id: uuid.UUID) -> bool:
        user = self._users.get(user_id)
        return user is not None and user.active

    async def active_user_by_employee_no(self, employee_no: str) -> uuid.UUID | None:
        user = self._by_employee_no.get(employee_no)
        return user.id if user is not None and user.active else None
