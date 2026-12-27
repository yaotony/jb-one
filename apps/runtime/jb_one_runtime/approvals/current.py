"""目前簽核人：一張進行中的單，目前這一關還在等（`pending`）的核准人。

給應用事件的 `current_approver_ids` 與內部介面
`GET /runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers`（平台收件人解析的
`current_approver` 規則，P6-a2 #68）共用。都在應用交易（應用請求角色）裡查。
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from jb_one_runtime.approvals.tables import IN_PROGRESS, PENDING, instances_table, steps_table
from jb_one_runtime.contracts import Environment
from jb_one_runtime.db import AppTarget, app_role_connection
from jb_one_runtime.errors import ErrorCode, RuntimeAppError


async def pending_approvers(
    conn: AsyncConnection, target: AppTarget, instance_id: uuid.UUID
) -> list[uuid.UUID]:
    """這張單目前還在等的核准人（只有目前這一關會有 `pending` 的列）；依 id 排序、不重複。"""
    steps = steps_table(target)
    rows = await conn.scalars(
        sa.select(steps.c.approver_user_id)
        .where(steps.c.instance_id == instance_id, steps.c.status == PENDING)
        .distinct()
        .order_by(steps.c.approver_user_id)
    )
    return list(rows)


async def current_approvers(
    conn: AsyncConnection, target: AppTarget, entity: str, record_id: uuid.UUID
) -> tuple[uuid.UUID | None, list[uuid.UUID]]:
    """（進行中的單 id, 目前這一關還在等的核准人）；沒有進行中的單回 (None, [])。"""
    instances = instances_table(target)
    instance_id = await conn.scalar(
        sa.select(instances.c.id).where(
            instances.c.entity == entity,
            instances.c.record_id == record_id,
            instances.c.status == IN_PROGRESS,
        )
    )
    if instance_id is None:
        return None, []
    return instance_id, await pending_approvers(conn, target, instance_id)


# ---- 內部介面（平台收件人解析的 current_approver 規則）----

_APP_SQL = sa.text(
    "SELECT id, test_version_id, current_version_id FROM applications WHERE code = :code"
)
_SCHEMA_SQL = sa.text("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = :schema)")
_ENTITY_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


async def lookup_current_approvers(
    engine: AsyncEngine, code: str, environment: Environment, entity: str, record_id: uuid.UUID
) -> dict[str, Any]:
    """`GET /runtime/internal/apps/{code}/records/{entity}/{record_id}/current-approvers`。

    應用不存在 404 `APP_NOT_FOUND`；這個環境還沒部署 404 `APP_NOT_DEPLOYED`；沒有進行中的單回
    `approver_ids: []`（不分辨記錄是否存在，平台只拿來決定收件人）。
    """
    try:
        target = AppTarget(code, environment)
    except ValueError:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用") from None
    if not _ENTITY_RE.fullmatch(entity):
        raise RuntimeAppError(404, ErrorCode.NOT_FOUND, "找不到這個資料類型")
    async with engine.connect() as conn:
        app = (await conn.execute(_APP_SQL, {"code": code})).first()
        if app is None:
            raise RuntimeAppError(404, ErrorCode.APP_NOT_FOUND, "找不到這個應用")
        exists = bool(await conn.scalar(_SCHEMA_SQL, {"schema": target.schema}))
    version_id = app.current_version_id if target.is_production else app.test_version_id
    if version_id is None or not exists:
        raise RuntimeAppError(404, ErrorCode.APP_NOT_DEPLOYED, "這個應用在這個環境還沒部署")
    async with app_role_connection(engine, target) as conn:
        instance_id, approvers = await current_approvers(conn, target, entity, record_id)
    return {
        "code": code,
        "environment": environment,
        "entity": entity,
        "record_id": str(record_id),
        "instance_id": None if instance_id is None else str(instance_id),
        "approver_ids": [str(user_id) for user_id in approvers],
    }
