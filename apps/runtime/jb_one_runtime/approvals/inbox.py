"""我的待簽：等我處理的步驟（`approval_steps.status = pending`、單還在簽核中、就是目前這一關）。

同一張單我在這一關有多個群時只列一次。排序：輪到我的時間（`pending_since`）舊到新。

- `collect`：在應用交易內查原始資料（應用角色）。
- `render`：交易結束後用平台連線查申請人與部門名稱，組成回應。
- `user_summary`：給內部介面用，跨某個環境所有已部署的應用彙總
  （`GET /runtime/internal/users/{id}/inbox?environment=`；正式環境看 `current_version_id`、
  測試環境看 `test_version_id`，兩個環境的待簽分開算，P5-e1 #139）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from jb_one_dsl import ApplicationDsl, load_dsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.approvals.tables import IN_PROGRESS, PENDING, instances_table, steps_table
from jb_one_runtime.cache import DslCache
from jb_one_runtime.contracts import Environment
from jb_one_runtime.db import AppTarget, app_role_connection
from jb_one_runtime.identities import IdentityReader, PlatformIdentityReader
from jb_one_runtime.identity import resolve_app_roles
from jb_one_runtime.logging import get_logger
from jb_one_runtime.records.serialize import to_json
from jb_one_runtime.records.tables import FieldSpec, build_entity_table

logger = get_logger(__name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_TS = FieldSpec("ts", "datetime")


async def collect(
    conn: AsyncConnection, target: AppTarget, dsl: ApplicationDsl, user_id: uuid.UUID
) -> list[dict[str, Any]]:
    instances = instances_table(target)
    steps = steps_table(target)
    items: list[dict[str, Any]] = []
    for approval in dsl.approvals:
        et = build_entity_table(dsl, target, approval.entity)
        if et is None:
            continue
        title_field = et.entity.title_field
        title = (
            sa.cast(et.col(title_field), sa.Text) if title_field else sa.null().cast(sa.Text)
        ).label("title")
        stmt = (
            sa.select(
                instances.c.id.label("instance_id"),
                instances.c.record_id,
                instances.c.transition,
                instances.c.created_at.label("submitted_at"),
                instances.c.requested_by,
                instances.c.requested_department_id,
                steps.c.step_code,
                steps.c.step_name,
                sa.func.min(steps.c.activated_at).label("pending_since"),
                et.col("state").label("state"),
                title,
            )
            .select_from(
                steps.join(instances, instances.c.id == steps.c.instance_id).join(
                    et.table, et.col("id") == instances.c.record_id
                )
            )
            .where(
                steps.c.approver_user_id == user_id,
                steps.c.status == PENDING,
                steps.c.seq == instances.c.current_step,
                instances.c.status == IN_PROGRESS,
                instances.c.entity == et.code,
                et.col("deleted_at").is_(None),
            )
            .group_by(
                instances.c.id,
                instances.c.record_id,
                instances.c.transition,
                instances.c.created_at,
                instances.c.requested_by,
                instances.c.requested_department_id,
                steps.c.step_code,
                steps.c.step_name,
                et.col("state"),
                *([et.col(title_field)] if title_field else []),
            )
        )
        for row in await conn.execute(stmt):
            items.append({**dict(row._mapping), "entity": et.code})
    items.sort(key=_order)
    return items


def _order(item: Mapping[str, Any]) -> tuple[Any, Any]:
    return (item["pending_since"] or item["submitted_at"], item["submitted_at"])


def detail_page(dsl: ApplicationDsl, entity: str) -> str | None:
    """這個實體在 DSL 裡第一個 detail 頁的代碼（前端用它開明細頁）；沒有就 None。"""
    return next(
        (p.code for p in dsl.pages if isinstance(p, m.DetailPage) and p.entity == entity), None
    )


def _names(dsl: ApplicationDsl, entity: str) -> tuple[str, dict[str, str], dict[str, str]]:
    found = next((e for e in dsl.entities if e.code == entity), None)
    approval = next((a for a in dsl.approvals if a.entity == entity), None)
    states = {s.code: s.name for s in approval.states} if approval else {}
    transitions = {t.code: t.name for t in approval.transitions} if approval else {}
    return (found.name if found else entity), states, transitions


async def render(
    ident: IdentityReader,
    entries: Sequence[tuple[Mapping[str, str] | None, ApplicationDsl, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """`entries` 是（應用 `{code, name}` 或 None、DSL、`collect` 的一筆）。"""
    raw = [item for _, _, item in entries]
    users = await ident.user_names({i["requested_by"] for i in raw})
    departments = await ident.department_names(
        {i["requested_department_id"] for i in raw if i["requested_department_id"]}
    )
    rendered: list[dict[str, Any]] = []
    for app, dsl, item in entries:
        entity_name, states, transitions = _names(dsl, item["entity"])
        department = item["requested_department_id"]
        entry: dict[str, Any] = {
            "instance_id": str(item["instance_id"]),
            "entity": {"code": item["entity"], "name": entity_name},
            "detail_page": detail_page(dsl, item["entity"]),
            "record_id": str(item["record_id"]),
            "title": item["title"],
            "state": {"code": item["state"], "name": states.get(item["state"], item["state"])}
            if item["state"] is not None
            else None,
            "transition": {
                "code": item["transition"],
                "name": transitions.get(item["transition"], item["transition"]),
            },
            "step": {"code": item["step_code"], "name": item["step_name"] or item["step_code"]},
            "requested_by": {
                "id": str(item["requested_by"]),
                "name": users.get(item["requested_by"], "（已刪除的使用者）"),
            },
            "requested_department": {"id": str(department), "name": departments.get(department)}
            if department
            else None,
            "submitted_at": to_json(_TS, item["submitted_at"]),
            "pending_since": to_json(_TS, item["pending_since"] or item["submitted_at"]),
        }
        if app is not None:
            entry = {"app": dict(app), **entry}
        rendered.append(entry)
    return rendered


# ---- 跨應用彙總（內部介面） ----

_APPS_SQL: dict[Environment, Any] = {
    "test": text(
        """
        SELECT a.id, a.code, a.name, a.test_version_id AS version_id
        FROM applications a
        WHERE a.test_version_id IS NOT NULL
        ORDER BY a.name, a.code
        """
    ),
    "production": text(
        """
        SELECT a.id, a.code, a.name, a.current_version_id AS version_id
        FROM applications a
        WHERE a.current_version_id IS NOT NULL
        ORDER BY a.name, a.code
        """
    ),
}
_DSL_SQL = text("SELECT dsl FROM app_versions WHERE id = :vid")
_SCHEMA_SQL = text("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = :schema)")


@dataclass
class UserSummary:
    environment: Environment = "test"
    apps: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    pending_total: int = 0
    unavailable_apps: list[str] = field(default_factory=list)

    def as_dict(self, user_id: uuid.UUID) -> dict[str, Any]:
        return {
            "user_id": str(user_id),
            "environment": self.environment,
            "pending_total": self.pending_total,
            "my_apps_count": sum(1 for app in self.apps if app["has_access"]),
            "apps": self.apps,
            "items": self.items,
            "unavailable_apps": self.unavailable_apps,
        }


async def user_summary(
    engine: AsyncEngine,
    dsl_cache: DslCache,
    user_id: uuid.UUID,
    limit: int,
    environment: Environment = "test",
) -> UserSummary:
    """使用者在這個環境所有已部署的應用：角色、待簽數與待簽清單（最多 `limit` 筆）。

    單一應用出錯（例如 schema 還沒建好）只記 log 並列在 `unavailable_apps`，不影響其他應用。
    兩個環境共用同一份應用角色指派，角色依該環境目前版本的 DSL 解析。
    """
    summary = UserSummary(environment=environment)
    raw_items: list[tuple[Mapping[str, str] | None, ApplicationDsl, Mapping[str, Any]]] = []
    async with engine.connect() as conn:
        apps = list(await conn.execute(_APPS_SQL[environment]))
    for app in apps:
        try:
            target = AppTarget(app.code, environment)
            dsl = dsl_cache.get(app.version_id, environment)
            async with engine.connect() as conn:
                if dsl is None:
                    dsl = load_dsl(await conn.scalar(_DSL_SQL, {"vid": app.version_id}))
                    dsl_cache.set(app.version_id, dsl, environment)
                roles = await resolve_app_roles(
                    conn, application_id=app.id, user_id=user_id, dsl=dsl
                )
                if roles is None:  # 使用者不存在或已停用
                    return UserSummary(environment=environment)
                deployed = bool(await conn.scalar(_SCHEMA_SQL, {"schema": target.schema}))
            items: list[dict[str, Any]] = []
            if deployed and dsl.approvals:
                async with app_role_connection(engine, target) as app_conn:
                    items = await collect(app_conn, target, dsl, user_id)
        except (SQLAlchemyError, ValueError) as exc:
            logger.warning(
                "runtime_inbox_app_unavailable", code=app.code, error_type=type(exc).__name__
            )
            summary.unavailable_apps.append(app.code)
            continue
        if not roles and not items:
            continue
        summary.apps.append(
            {
                "code": app.code,
                "name": app.name,
                "has_access": bool(roles),
                "roles": [{"code": role.code, "name": role.name} for role in roles],
                "pending_count": len(items),
            }
        )
        summary.pending_total += len(items)
        ref = {"code": app.code, "name": app.name}
        raw_items += [(ref, dsl, item) for item in items]
    raw_items.sort(key=lambda t: _order(t[2]))
    if limit > 0 and raw_items:
        async with engine.connect() as conn:
            summary.items = await render(PlatformIdentityReader(conn), raw_items[:limit])
    return summary
