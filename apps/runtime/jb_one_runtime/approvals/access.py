"""核准人的檢視權：被指派簽核某筆記錄的人（任何一張單、任何一關），即使不在讀取範圍內、甚至沒有
應用角色，也看得到這筆記錄的明細、異動紀錄與簽核鏈，並能對自己那一關核准或退回。"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_runtime.approvals.tables import instances_table, steps_table
from jb_one_runtime.db import AppTarget


async def is_approver(
    conn: AsyncConnection, target: AppTarget, entity: str, record_id: uuid.UUID, user_id: uuid.UUID
) -> bool:
    instances = instances_table(target)
    steps = steps_table(target)
    stmt = (
        sa.select(sa.literal(1))
        .select_from(steps.join(instances, instances.c.id == steps.c.instance_id))
        .where(
            instances.c.entity == entity,
            instances.c.record_id == record_id,
            steps.c.approver_user_id == user_id,
        )
        .limit(1)
    )
    return (await conn.scalar(stmt)) is not None
