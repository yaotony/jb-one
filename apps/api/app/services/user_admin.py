"""使用者管理（建立、查詢、修改、停用、解除 SSO 綁定、CSV 匯入）。

權限與範圍：
- 端點用 `require_permissions` 擋權限碼；這裡再用 `DepartmentScope` 擋部門範圍
  （Department Admin 只能碰自己部門含下層的使用者，ADR-0010 精神同 Project 可見性）。
- 不能管理「權限比自己高」的使用者，也不能指派「權限比自己高」的角色，
  避免 Department Admin 把自己或別人升成 System Admin。
- 稽核寫入用獨立 session，業務交易 commit 之後才寫。
"""

from __future__ import annotations

import asyncio
import csv
import io
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.core.permissions import GENERAL_USER, SYSTEM_ADMIN
from app.core.security import hash_password
from app.models import Department, RefreshToken, Role, User, UserRole
from app.schemas.auth import DepartmentSummary, RoleSummary
from app.schemas.common import ErrorCode
from app.schemas.users import UserCreate, UserItem, UserUpdate
from app.services.audit import AuditRecorder
from app.services.department_tree import department_subtree_ids
from app.services.identity import load_permission_codes, role_permission_map
from app.services.scope import DepartmentScope

USER_RESOURCE = "user"
ACTIVE = "active"
DISABLED = "disabled"

# 稽核 action 名稱
USER_CREATED = "user.created"
USER_UPDATED = "user.updated"
USER_DISABLED = "user.disabled"
USER_ENABLED = "user.enabled"
USER_ROLES_CHANGED = "user.roles_changed"
USER_CREDENTIAL_RESET = "user.credential_reset"
USER_SSO_UNBOUND = "user.sso_unbound"
USER_IMPORTED = "user.imported"

IMPORT_MAX_BYTES = 1024 * 1024
IMPORT_MAX_ROWS = 5000
IMPORT_REQUIRED_COLUMNS = ("employee_no", "username", "email", "department_code")
IMPORT_ROLE_SEPARATOR = ";"

SORT_COLUMNS: dict[str, InstrumentedAttribute[Any]] = {
    "employee_no": User.employee_no,
    "username": User.username,
    "email": User.email,
    "status": User.status,
    "created_at": User.created_at,
    "last_login_at": User.last_login_at,
    "department": Department.name,
}


def _validation(message: str, details: list[Any] | None = None) -> AppError:
    return AppError(422, ErrorCode.VALIDATION_ERROR, message, details=details)


def _conflict(message: str, details: list[Any] | None = None) -> AppError:
    return AppError(409, ErrorCode.CONFLICT, message, details=details)


def _forbidden(message: str) -> AppError:
    return AppError(403, ErrorCode.FORBIDDEN, message)


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class ListParams:
    page: int
    page_size: int
    sort: str
    descending: bool
    q: str | None
    department_id: uuid.UUID | None
    status: str | None


class UserAdminService:
    def __init__(
        self,
        session: AsyncSession,
        audit: AuditRecorder,
        current: CurrentUser,
        scope: DepartmentScope,
    ) -> None:
        self._session = session
        self._audit = audit
        self._current = current
        self._scope = scope

    # ---- 查詢 ----

    async def list_users(self, params: ListParams) -> tuple[list[UserItem], int]:
        filters: list[ColumnElement[bool]] = []
        if self._scope.department_ids is not None:
            filters.append(User.department_id.in_(self._scope.department_ids))
        if params.department_id is not None:
            self._scope.require(params.department_id)
            subtree = await department_subtree_ids(self._session, params.department_id)
            filters.append(User.department_id.in_(subtree))
        if params.status:
            filters.append(User.status == params.status)
        if params.q:
            pattern = f"%{escape_like(params.q.strip())}%"
            filters.append(
                User.username.ilike(pattern, escape="\\")
                | User.employee_no.ilike(pattern, escape="\\")
                | User.email.ilike(pattern, escape="\\")
            )

        total = await self._session.scalar(select(func.count()).select_from(User).where(*filters))
        order = SORT_COLUMNS[params.sort]
        stmt = (
            select(User, Department)
            .join(Department, Department.id == User.department_id)
            .where(*filters)
            .order_by(order.desc() if params.descending else order.asc(), User.id)
            .offset((params.page - 1) * params.page_size)
            .limit(params.page_size)
        )
        rows = (await self._session.execute(stmt)).all()
        items = await self._to_items([(user, department) for user, department in rows])
        return items, int(total or 0)

    async def get_user(self, user_id: uuid.UUID) -> UserItem:
        user = await self._load_in_scope(user_id)
        return (await self._to_items([(user, await self._department(user.department_id))]))[0]

    # ---- 建立 ----

    async def create_user(self, payload: UserCreate) -> UserItem:
        department = await self._department_in_scope(payload.department_id)
        email = payload.email.strip().lower()
        employee_no = payload.employee_no.strip()
        username = payload.username.strip()
        await self._ensure_unique(employee_no=employee_no, email=email, username=username)
        roles = await self._resolve_assignable_roles(payload.role_codes)

        password_login = payload.password_login_enabled
        if password_login is None:
            password_login = payload.password is not None
        if password_login and payload.password is None:
            raise _validation("開啟帳密登入需要同時設定初始密碼")

        user = User(
            employee_no=employee_no,
            username=username,
            email=email,
            password_hash=(
                await asyncio.to_thread(hash_password, payload.password)
                if payload.password
                else None
            ),
            password_login_enabled=password_login,
            department_id=department.id,
            status=ACTIVE,
        )
        self._session.add(user)
        try:
            await self._session.flush()
            for role in roles:
                self._session.add(UserRole(user_id=user.id, role_id=role.id))
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise _conflict("員工編號、帳號名稱或 email 已被使用") from None

        await self._audit.record(
            USER_CREATED,
            USER_RESOURCE,
            user.id,
            {
                "employee_no": employee_no,
                "email": email,
                "department_id": str(department.id),
                "role_codes": sorted(role.code for role in roles),
                "local_login_enabled": password_login,
            },
        )
        return (await self._to_items([(user, department)]))[0]

    # ---- 修改 ----

    async def update_user(self, user_id: uuid.UUID, payload: UserUpdate) -> UserItem:
        user = await self._load_in_scope(user_id)
        await self._ensure_manageable(user)
        is_self = user.id == self._current.user.id
        changes: dict[str, dict[str, Any]] = {}

        if payload.username is not None and payload.username.strip() != user.username:
            username = payload.username.strip()
            await self._ensure_unique(username=username, exclude_id=user.id)
            changes["username"] = {"from": user.username, "to": username}
            user.username = username

        if payload.email is not None and payload.email.strip().lower() != user.email.lower():
            email = payload.email.strip().lower()
            await self._ensure_unique(email=email, exclude_id=user.id)
            changes["email"] = {"from": user.email, "to": email}
            user.email = email

        if payload.department_id is not None and payload.department_id != user.department_id:
            department = await self._department_in_scope(payload.department_id)
            changes["department_id"] = {
                "from": str(user.department_id),
                "to": str(department.id),
            }
            user.department_id = department.id

        status_change: str | None = None
        if payload.status is not None and payload.status != user.status:
            if payload.status == DISABLED:
                if is_self:
                    raise _conflict("不能停用自己的帳號")
                await self._ensure_not_last_system_admin(user.id)
            status_change = payload.status
            user.status = payload.status

        if payload.password_login_enabled is not None and (
            payload.password_login_enabled != user.password_login_enabled
        ):
            if payload.password_login_enabled and not (user.password_hash or payload.password):
                raise _validation("開啟帳密登入需要同時設定密碼")
            changes["local_login_enabled"] = {
                "from": user.password_login_enabled,
                "to": payload.password_login_enabled,
            }
            user.password_login_enabled = payload.password_login_enabled

        credential_reset = False
        if payload.password is not None:
            user.password_hash = await asyncio.to_thread(hash_password, payload.password)
            credential_reset = True

        roles_diff: dict[str, list[str]] | None = None
        if payload.role_codes is not None:
            roles_diff = await self._apply_roles(user, payload.role_codes, is_self=is_self)

        now = datetime.now(UTC)
        if status_change == DISABLED or credential_reset:
            # 停用或重設密碼後，既有登入都失效（access token 另外由 status 檢查擋下）
            await self._session.execute(
                update(RefreshToken)
                .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
                .values(revoked_at=now)
            )
        try:
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise _conflict("帳號名稱或 email 已被使用") from None

        if changes:
            await self._audit.record(USER_UPDATED, USER_RESOURCE, user.id, {"changes": changes})
        if status_change is not None:
            action = USER_DISABLED if status_change == DISABLED else USER_ENABLED
            await self._audit.record(action, USER_RESOURCE, user.id, {})
        if roles_diff is not None and (roles_diff["added"] or roles_diff["removed"]):
            await self._audit.record(USER_ROLES_CHANGED, USER_RESOURCE, user.id, roles_diff)
        if credential_reset:
            await self._audit.record(USER_CREDENTIAL_RESET, USER_RESOURCE, user.id, {})
        return (await self._to_items([(user, await self._department(user.department_id))]))[0]

    async def unbind_sso(self, user_id: uuid.UUID) -> UserItem:
        user = await self._load_in_scope(user_id)
        await self._ensure_manageable(user)
        if user.external_subject is None:
            raise _conflict("這個帳號沒有綁定 SSO")
        previous = user.external_subject
        user.external_subject = None
        await self._session.commit()
        await self._audit.record(
            USER_SSO_UNBOUND, USER_RESOURCE, user.id, {"previous_subject": previous}
        )
        return (await self._to_items([(user, await self._department(user.department_id))]))[0]

    # ---- CSV 匯入 ----

    async def import_csv(self, raw: bytes) -> int:
        """整批成功或整批失敗。欄位缺漏回 422，重複回 409，兩者都帶行號（檔案行號，標題為 1）。"""
        if len(raw) > IMPORT_MAX_BYTES:
            raise _validation(f"檔案超過 {IMPORT_MAX_BYTES // 1024} KB 上限")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise _validation("檔案不是 UTF-8 編碼，請另存為 CSV UTF-8") from None

        reader = csv.DictReader(io.StringIO(text))
        header = [name.strip() for name in (reader.fieldnames or [])]
        missing_columns = [c for c in IMPORT_REQUIRED_COLUMNS if c not in header]
        if missing_columns:
            raise _validation(
                f"缺少欄位：{', '.join(missing_columns)}",
                [{"row": 1, "field": c, "message": "標題列缺少這個欄位"} for c in missing_columns],
            )
        reader.fieldnames = header

        rows: list[tuple[int, dict[str, str]]] = []
        for record in reader:
            if len(rows) >= IMPORT_MAX_ROWS:
                raise _validation(f"一次最多匯入 {IMPORT_MAX_ROWS} 筆")
            cells = {key: (value or "").strip() for key, value in record.items() if key}
            if not any(cells.values()):
                continue  # 全空白的行略過
            rows.append((reader.line_num, cells))
        if not rows:
            raise _validation("檔案沒有任何資料列")

        problems: list[dict[str, Any]] = []
        for line, cells in rows:
            for column in IMPORT_REQUIRED_COLUMNS:
                if not cells.get(column):
                    problems.append({"row": line, "field": column, "message": "此欄位必填"})
            email = cells.get("email", "")
            if email and not ("@" in email and " " not in email):
                problems.append({"row": line, "field": "email", "message": "email 格式不正確"})
        if problems:
            raise _validation("CSV 內容有誤，整批未匯入", problems)

        # 部門與角色
        department_codes = {cells["department_code"] for _, cells in rows}
        departments = {
            d.code: d
            for d in (
                await self._session.scalars(
                    select(Department).where(Department.code.in_(department_codes))
                )
            ).all()
        }
        role_codes = {code for _, cells in rows for code in _split_roles(cells.get("roles", ""))}
        roles = {
            r.code: r
            for r in (
                await self._session.scalars(select(Role).where(Role.code.in_(role_codes)))
            ).all()
        }
        role_permissions = await role_permission_map(self._session, [r.id for r in roles.values()])
        for line, cells in rows:
            department = departments.get(cells["department_code"])
            if department is None:
                problems.append(
                    {"row": line, "field": "department_code", "message": "找不到這個部門代碼"}
                )
            elif not self._scope.allows(department.id):
                problems.append(
                    {"row": line, "field": "department_code", "message": "不在你的部門範圍內"}
                )
            for code in _split_roles(cells.get("roles", "")):
                role = roles.get(code)
                if role is None:
                    problems.append(
                        {"row": line, "field": "roles", "message": f"找不到角色 {code}"}
                    )
                elif not role_permissions[role.id] <= self._current.permissions:
                    problems.append(
                        {"row": line, "field": "roles", "message": f"不能指派角色 {code}"}
                    )
        if problems:
            raise _validation("CSV 內容有誤，整批未匯入", problems)

        duplicates = await self._import_duplicates(rows)
        if duplicates:
            raise _conflict("員工編號、帳號名稱或 email 重複，整批未匯入", duplicates)

        default_role = await self._session.scalar(select(Role).where(Role.code == GENERAL_USER))
        created: list[User] = []
        try:
            for _, cells in rows:
                user = User(
                    employee_no=cells["employee_no"],
                    username=cells["username"],
                    email=cells["email"].lower(),
                    password_hash=None,
                    password_login_enabled=False,
                    department_id=departments[cells["department_code"]].id,
                    status=ACTIVE,
                )
                self._session.add(user)
                await self._session.flush()
                codes = _split_roles(cells.get("roles", ""))
                chosen = [roles[c] for c in codes] or ([default_role] if default_role else [])
                for role in chosen:
                    self._session.add(UserRole(user_id=user.id, role_id=role.id))
                created.append(user)
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise _conflict("員工編號、帳號名稱或 email 重複，整批未匯入") from None

        await self._audit.record(
            USER_IMPORTED,
            USER_RESOURCE,
            None,
            {"count": len(created), "employee_nos": [u.employee_no for u in created]},
        )
        return len(created)

    async def _import_duplicates(
        self, rows: Sequence[tuple[int, dict[str, str]]]
    ) -> list[dict[str, Any]]:
        problems: list[dict[str, Any]] = []
        seen: dict[tuple[str, str], int] = {}
        for line, cells in rows:
            keys = (
                ("employee_no", cells["employee_no"]),
                ("username", cells["username"].lower()),
                ("email", cells["email"].lower()),
            )
            for key in keys:
                first = seen.setdefault(key, line)
                if first != line:
                    problems.append(
                        {
                            "row": line,
                            "field": key[0],
                            "message": f"與檔案第 {first} 行重複",
                        }
                    )
        employee_nos = {c["employee_no"] for _, c in rows}
        usernames = {c["username"].lower() for _, c in rows}
        emails = {c["email"].lower() for _, c in rows}
        existing_no = set(
            (
                await self._session.scalars(
                    select(User.employee_no).where(User.employee_no.in_(employee_nos))
                )
            ).all()
        )
        existing_name = set(
            (
                await self._session.scalars(
                    select(func.lower(User.username)).where(
                        func.lower(User.username).in_(usernames)
                    )
                )
            ).all()
        )
        existing_email = set(
            (
                await self._session.scalars(
                    select(func.lower(User.email)).where(func.lower(User.email).in_(emails))
                )
            ).all()
        )
        for line, cells in rows:
            if cells["employee_no"] in existing_no:
                problems.append({"row": line, "field": "employee_no", "message": "員工編號已存在"})
            if cells["username"].lower() in existing_name:
                problems.append({"row": line, "field": "username", "message": "帳號名稱已存在"})
            if cells["email"].lower() in existing_email:
                problems.append({"row": line, "field": "email", "message": "email 已存在"})
        return sorted(problems, key=lambda p: (p["row"], p["field"]))

    # ---- 內部輔助 ----

    async def _department(self, department_id: uuid.UUID) -> Department:
        department = await self._session.get(Department, department_id)
        assert department is not None  # noqa: S101 - users.department_id 有 FK
        return department

    async def _department_in_scope(self, department_id: uuid.UUID) -> Department:
        department = await self._session.get(Department, department_id)
        if department is None:
            raise _validation("找不到指定的部門", [{"field": "department_id"}])
        self._scope.require(department.id, "不能把使用者放到你的部門範圍之外")
        return department

    async def _load_in_scope(self, user_id: uuid.UUID) -> User:
        user = await self._session.get(User, user_id)
        if user is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到請求的資源")
        self._scope.require(user.department_id, "這位使用者不在你的部門範圍內")
        return user

    async def _ensure_manageable(self, user: User) -> None:
        if user.id == self._current.user.id:
            return
        target_permissions = await load_permission_codes(self._session, user.id)
        if not target_permissions <= self._current.permissions:
            raise _forbidden("不能管理權限比自己高的使用者")

    async def _ensure_unique(
        self,
        *,
        employee_no: str | None = None,
        email: str | None = None,
        username: str | None = None,
        exclude_id: uuid.UUID | None = None,
    ) -> None:
        details: list[dict[str, str]] = []
        checks: list[tuple[str, ColumnElement[bool]]] = []
        if employee_no is not None:
            checks.append(("employee_no", User.employee_no == employee_no))
        if email is not None:
            checks.append(("email", func.lower(User.email) == email.lower()))
        if username is not None:
            checks.append(("username", func.lower(User.username) == username.lower()))
        for field, condition in checks:
            stmt = select(User.id).where(condition)
            if exclude_id is not None:
                stmt = stmt.where(User.id != exclude_id)
            if await self._session.scalar(stmt.limit(1)) is not None:
                details.append({"field": field, "message": "已被使用"})
        if details:
            raise _conflict("員工編號、帳號名稱或 email 已被使用", details)

    async def _resolve_assignable_roles(self, codes: Sequence[str]) -> list[Role]:
        unique = sorted(set(codes))
        if not unique:
            return []
        roles = list((await self._session.scalars(select(Role).where(Role.code.in_(unique)))).all())
        found = {r.code for r in roles}
        unknown = [c for c in unique if c not in found]
        if unknown:
            raise _validation(
                f"找不到角色：{', '.join(unknown)}",
                [{"field": "role_codes", "message": f"找不到角色 {c}"} for c in unknown],
            )
        permissions = await role_permission_map(self._session, [r.id for r in roles])
        for role in roles:
            if not permissions[role.id] <= self._current.permissions:
                raise _forbidden(f"不能指派權限比自己高的角色：{role.code}")
        return roles

    async def _apply_roles(
        self, user: User, codes: Sequence[str], *, is_self: bool
    ) -> dict[str, list[str]]:
        wanted = await self._resolve_assignable_roles(codes)
        current_rows = (
            await self._session.execute(
                select(UserRole, Role.code)
                .join(Role, Role.id == UserRole.role_id)
                .where(UserRole.user_id == user.id)
            )
        ).all()
        current_codes = {code for _, code in current_rows}
        wanted_codes = {r.code for r in wanted}
        added = sorted(wanted_codes - current_codes)
        removed = sorted(current_codes - wanted_codes)
        if (added or removed) and is_self:
            raise _conflict("不能修改自己的角色，請請其他管理者協助")
        if SYSTEM_ADMIN in removed:
            await self._ensure_not_last_system_admin(user.id)
        # 無法指派的既有角色（權限比操作者高）也不能被移除
        if removed:
            removed_roles = list(
                (await self._session.scalars(select(Role).where(Role.code.in_(removed)))).all()
            )
            permissions = await role_permission_map(self._session, [r.id for r in removed_roles])
            for role in removed_roles:
                if not permissions[role.id] <= self._current.permissions:
                    raise _forbidden(f"不能移除權限比自己高的角色：{role.code}")
        for user_role, code in current_rows:
            if code in removed:
                await self._session.delete(user_role)
        for role in wanted:
            if role.code in added:
                self._session.add(UserRole(user_id=user.id, role_id=role.id))
        return {"added": added, "removed": removed}

    async def _ensure_not_last_system_admin(self, user_id: uuid.UUID) -> None:
        holds_role = await self._session.scalar(
            select(UserRole.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(UserRole.user_id == user_id, Role.code == SYSTEM_ADMIN)
        )
        if holds_role is None:
            return
        others = await self._session.scalar(
            select(func.count())
            .select_from(UserRole)
            .join(Role, Role.id == UserRole.role_id)
            .join(User, User.id == UserRole.user_id)
            .where(Role.code == SYSTEM_ADMIN, User.status == ACTIVE, User.id != user_id)
        )
        if not others:
            raise _conflict("這是最後一位啟用中的 System Admin，不能停用或移除其角色")

    async def _to_items(self, pairs: Sequence[tuple[User, Department]]) -> list[UserItem]:
        if not pairs:
            return []
        ids = [user.id for user, _ in pairs]
        rows = (
            await self._session.execute(
                select(UserRole.user_id, Role.code, Role.name)
                .join(Role, Role.id == UserRole.role_id)
                .where(UserRole.user_id.in_(ids))
                .order_by(Role.code)
            )
        ).all()
        roles_by_user: dict[uuid.UUID, list[RoleSummary]] = {}
        for user_id, code, name in rows:
            roles_by_user.setdefault(user_id, []).append(RoleSummary(code=code, name=name))
        return [
            UserItem(
                id=user.id,
                employee_no=user.employee_no,
                username=user.username,
                email=user.email,
                status=user.status,
                password_login_enabled=user.password_login_enabled,
                sso_bound=user.external_subject is not None,
                department=DepartmentSummary(
                    id=department.id, code=department.code, name=department.name
                ),
                roles=roles_by_user.get(user.id, []),
                last_login_at=user.last_login_at,
                created_at=user.created_at,
            )
            for user, department in pairs
        ]


def _split_roles(cell: str) -> list[str]:
    return [part.strip() for part in cell.split(IMPORT_ROLE_SEPARATOR) if part.strip()]
