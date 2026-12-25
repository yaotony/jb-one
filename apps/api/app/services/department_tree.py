"""部門樹查詢（最小版本）：某部門本身加上所有下層部門。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Department


async def department_subtree_ids(session: AsyncSession, root_id: uuid.UUID) -> frozenset[uuid.UUID]:
    """回傳 `root_id` 與其所有下層部門的 id。

    用 `UNION`（去重）而不是 `UNION ALL`，即使資料裡出現環也會結束。
    """
    tree = (
        select(Department.id).where(Department.id == root_id).cte("department_tree", recursive=True)
    )
    tree = tree.union(select(Department.id).join(tree, Department.parent_id == tree.c.id))
    rows = await session.scalars(select(tree.c.id))
    return frozenset(rows.all())


async def department_ancestor_ids(
    session: AsyncSession, department_id: uuid.UUID
) -> frozenset[uuid.UUID]:
    """回傳 `department_id` 本身與所有上層部門的 id（遞迴往上，UNION 去重）。"""
    chain = (
        select(Department.id, Department.parent_id)
        .where(Department.id == department_id)
        .cte("department_ancestors", recursive=True)
    )
    chain = chain.union(
        select(Department.id, Department.parent_id).join(chain, Department.id == chain.c.parent_id)
    )
    rows = await session.scalars(select(chain.c.id))
    return frozenset(rows.all())


def order_departments(departments: Sequence[Department]) -> list[tuple[Department, int, int]]:
    """把部門排成階層（深度優先，同層依名稱、代碼），回傳 `(部門, 深度, 下層數)`。

    上層不在 `departments` 裡的部門視為頂層（深度 0），供「只看得到部分部門」的範圍使用。
    """
    visible = {d.id for d in departments}
    children: dict[uuid.UUID | None, list[Department]] = {}
    for department in departments:
        key = department.parent_id if department.parent_id in visible else None
        children.setdefault(key, []).append(department)
    for siblings in children.values():
        siblings.sort(key=lambda d: (d.name, d.code))

    ordered: list[tuple[Department, int, int]] = []

    def walk(parent: uuid.UUID | None, depth: int) -> None:
        for department in children.get(parent, []):
            ordered.append((department, depth, len(children.get(department.id, []))))
            walk(department.id, depth + 1)

    walk(None, 0)
    return ordered
