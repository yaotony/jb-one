"""部門樹查詢（最小版本）：某部門本身加上所有下層部門。"""

from __future__ import annotations

import uuid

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
