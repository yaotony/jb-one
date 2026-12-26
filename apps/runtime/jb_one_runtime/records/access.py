"""資料列範圍（row scope）：哪些記錄對使用者的哪個動作可見／可做。

D2：每個動作各自計算，集合是「有這個動作的各角色範圍的真正聯集」（各範圍條件 OR 起來），
不是只取最寬的一個（own 和 department 互不包含）。
- `all`：全部；`own`：`created_by` 是使用者；`department`：`created_department_id` 是使用者目前
  的部門；`department_tree`：`created_department_id` 在使用者部門與所有下層部門之內。
- 集合是空的（沒有任何角色有這個動作）→ 什麼都看不到。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import ColumnElement, FromClause

from jb_one_dsl import ApplicationDsl


class ScopeSubject(Protocol):
    """範圍判斷需要的使用者資訊（`RequestContext` 符合）。"""

    @property
    def user_id(self) -> uuid.UUID: ...

    @property
    def department_id(self) -> uuid.UUID: ...

    @property
    def dept_tree_ids(self) -> tuple[uuid.UUID, ...]: ...


def action_scopes(
    dsl: ApplicationDsl, entity_code: str, role_codes: Collection[str]
) -> dict[str, frozenset[str]]:
    """動作 → 有這個動作的角色的 scope 集合（沒有任何角色有的動作不會出現在結果裡）。"""
    result: dict[str, set[str]] = {}
    for permission in dsl.permissions:
        if permission.entity != entity_code or permission.role not in role_codes:
            continue
        for action in permission.actions:
            result.setdefault(action, set()).add(permission.scope)
    return {action: frozenset(scopes) for action, scopes in result.items()}


def scope_condition(
    table: FromClause, scopes: frozenset[str], subject: ScopeSubject
) -> ColumnElement[bool]:
    """範圍集合 → SQLAlchemy 條件（各範圍 OR；空集合 → false）。`table` 可以是 alias。"""
    if "all" in scopes:
        return sa.true()
    parts: list[ColumnElement[bool]] = []
    if "own" in scopes:
        parts.append(table.c.created_by == subject.user_id)
    if "department" in scopes:
        parts.append(table.c.created_department_id == subject.department_id)
    if "department_tree" in scopes:
        tree = sa.literal(
            list(subject.dept_tree_ids or (subject.department_id,)),
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
        )
        parts.append(table.c.created_department_id == sa.any_(tree))
    if not parts:
        return sa.false()
    return sa.or_(*parts)


def record_allows(
    record_row: Mapping[str, Any], scopes: frozenset[str], subject: ScopeSubject
) -> bool:
    """用 Python 對一筆記錄做同樣的判斷（要有 `created_by`、`created_department_id` 兩個鍵）。"""
    if "all" in scopes:
        return True
    created_by = record_row.get("created_by")
    department = record_row.get("created_department_id")
    if "own" in scopes and created_by == subject.user_id:
        return True
    if "department" in scopes and department is not None and department == subject.department_id:
        return True
    if "department_tree" in scopes and department is not None:
        return department in (subject.dept_tree_ids or (subject.department_id,))
    return False
