"""由 DSL 與使用者的應用角色產生 manifest（純函式，不碰資料庫）。

manifest 只包含這位使用者「看得到」的內容：
- 可見性：`roles` 空陣列＝所有應用角色都看得到，否則要與使用者角色有交集。
- 頁面依自己的 `roles` 過濾；選單項目本身的 `roles` 通過、且指到的頁面看得到才顯示
  （`service_page` 只看本身的 `roles`）；群組要本身通過且至少有一個看得到的子項。
- 實體一律全列，`actions` 是使用者各角色在該實體權限的聯集、`scope` 取最寬；沒有權限時
  `actions: []`、`scope: null`。
- 簽核 `transitions` 只列 `roles` 與使用者角色有交集的。
- 系統欄位來自 `SYSTEM_FIELD_TYPES`，不含 `deleted_at`（軟刪除的資料 runtime 一律不回傳）。
- 報表（P6-e）：只列 `roles` 與使用者角色有交集（或沒寫 `roles`）的報表定義。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from typing import Any

from jb_one_dsl import SYSTEM_FIELD_TYPES, ApplicationDsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.contracts import TargetEnvironment
from jb_one_runtime.identity import DepartmentRef, RoleRef

_ACTION_ORDER = ("create", "read", "update", "delete")
# 由寬到窄
_SCOPE_ORDER = ("all", "department_tree", "department", "own")
_HIDDEN_SYSTEM_FIELDS = frozenset({"deleted_at"})


def _visible(required_roles: Sequence[str], user_roles: Collection[str]) -> bool:
    return not required_roles or any(role in user_roles for role in required_roles)


def _dump(model: Any) -> dict[str, Any]:
    dumped: dict[str, Any] = model.model_dump(mode="json", by_alias=True, exclude_unset=True)
    return dumped


def _menu_link(
    item: m.MenuLink, user_roles: Collection[str], visible_pages: Collection[str]
) -> dict[str, Any] | None:
    if not _visible(item.roles, user_roles):
        return None
    if isinstance(item, m.MenuServicePageItem):
        return {
            "type": "service_page",
            "name": item.name,
            "service": item.service_page.service,
            "page": item.service_page.page,
        }
    if item.page not in visible_pages:
        return None
    return {"type": "page", "name": item.name, "page": item.page}


def _menu(
    dsl: ApplicationDsl, user_roles: Collection[str], visible_pages: Collection[str]
) -> list[dict[str, Any]]:
    menu: list[dict[str, Any]] = []
    for item in dsl.menu:
        if isinstance(item, m.MenuGroup):
            if not _visible(item.roles, user_roles):
                continue
            children = [
                link
                for child in item.children
                if (link := _menu_link(child, user_roles, visible_pages)) is not None
            ]
            if children:
                menu.append({"type": "group", "name": item.name, "children": children})
        elif (link := _menu_link(item, user_roles, visible_pages)) is not None:
            menu.append(link)
    return menu


def _entity_access(
    dsl: ApplicationDsl, entity_code: str, user_roles: Collection[str]
) -> tuple[list[str], str | None]:
    permissions = [p for p in dsl.permissions if p.entity == entity_code and p.role in user_roles]
    actions: set[str] = {action for p in permissions for action in p.actions}
    scopes: set[str] = {p.scope for p in permissions}
    ordered_actions = [action for action in _ACTION_ORDER if action in actions]
    scope = next((s for s in _SCOPE_ORDER if s in scopes), None)
    return ordered_actions, scope


def _entities(dsl: ApplicationDsl, user_roles: Collection[str]) -> list[dict[str, Any]]:
    approvals = {approval.entity: approval for approval in dsl.approvals}
    system_fields = [
        {"code": code, "type": field_type}
        for code, field_type in SYSTEM_FIELD_TYPES.items()
        if code not in _HIDDEN_SYSTEM_FIELDS
    ]
    entities: list[dict[str, Any]] = []
    for entity in dsl.entities:
        actions, scope = _entity_access(dsl, entity.code, user_roles)
        approval = approvals.get(entity.code)
        entities.append(
            {
                "code": entity.code,
                "name": entity.name,
                "title_field": entity.title_field,
                "soft_delete": entity.soft_delete,
                "fields": [_dump(field) for field in entity.fields],
                "system_fields": system_fields,
                "actions": actions,
                "scope": scope,
                "initial_state": approval.initial_state if approval else None,
                "states": [_dump(state) for state in approval.states] if approval else [],
                "transitions": [
                    {"code": t.code, "name": t.name, "from": list(t.from_), "to": t.to}
                    for t in (approval.transitions if approval else [])
                    if any(role in user_roles for role in t.roles)
                ],
            }
        )
    return entities


def build_manifest(
    *,
    code: str,
    name: str,
    environment: TargetEnvironment,
    version_id: uuid.UUID,
    version: int,
    dsl_version: str,
    dsl: ApplicationDsl,
    user_id: uuid.UUID,
    user_name: str,
    department: DepartmentRef | None,
    roles: Sequence[RoleRef],
) -> dict[str, Any]:
    user_roles = {role.code for role in roles}
    visible_pages = [page for page in dsl.pages if _visible(page.roles, user_roles)]
    visible_page_codes = {page.code for page in visible_pages}
    dashboard_codes = {
        page.dashboard for page in visible_pages if isinstance(page, m.DashboardPage)
    }
    return {
        "app": {"code": code, "name": name, "description": dsl.app.description},
        "environment": environment,
        "version": {"id": str(version_id), "version": version, "dsl_version": dsl_version},
        "user": {
            "id": str(user_id),
            "name": user_name,
            "department": {"id": str(department.id), "name": department.name}
            if department
            else None,
            "roles": [{"code": role.code, "name": role.name} for role in roles],
        },
        "menu": _menu(dsl, user_roles, visible_page_codes),
        "pages": [_dump(page) for page in visible_pages],
        "entities": _entities(dsl, user_roles),
        "dashboards": [_dump(d) for d in dsl.dashboards if d.code in dashboard_codes],
        # 使用者能看的報表（`roles` 與使用者角色有交集或空）；頁面另依自己的 `roles` 過濾
        "reports": [_dump(r) for r in dsl.reports if _visible(r.roles, user_roles)],
    }
