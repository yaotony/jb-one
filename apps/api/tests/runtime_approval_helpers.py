"""簽核引擎（#84）整合測試的共用輔助。

組織（部門主管寫在 `departments.manager_user_id`）：

    T（主管 tm）
    └── P（主管 pm）
        └── C（沒有主管 → 往上找到 pm）
    X（沒有主管，也沒有上層 → 送出時 422）
    IT（資訊部）

使用者：a1（P）、a2（C）、ax（X）是一般員工（MVP 的 applicant 是 default 角色）；pm、tm 有
manager 角色；s1、s2（IT）有 it_staff 角色。DSL 是 MVP 範例（`dsl_for`），可以用 `dsl_transform`
在部署前修改。
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import asyncpg
import httpx

from jb_one_dsl import load_dsl
from tests.application_helpers import assign_role, dsl_for
from tests.conftest import AccountFixture, ClientFactory
from tests.project_helpers import create_department, create_user_in
from tests.runtime_crud_helpers import deploy_crud, valid_work_request
from tests.runtime_helpers import (
    AppFixture,
    RuntimeDb,
    create_app_fixture,
    execute,
    fetch_all,
    runtime_client,
    user_token,
)


def approval_dsl(
    code: str, transform: Callable[[dict[str, Any]], None] | None = None
) -> dict[str, Any]:
    dsl = dsl_for(code)
    if transform is not None:
        transform(dsl)
    load_dsl(copy.deepcopy(dsl))  # 必須通過 DSL 驗證
    return dsl


def submit_transition(dsl: dict[str, Any]) -> dict[str, Any]:
    approval = dsl["approvals"][0]
    found: dict[str, Any] = next(t for t in approval["transitions"] if t["code"] == "submit")
    return found


@dataclass
class ApprovalWorld:
    db: RuntimeDb
    client: httpx.AsyncClient
    app: AppFixture
    departments: dict[str, uuid.UUID]
    users: dict[str, AccountFixture] = field(default_factory=dict)

    @property
    def schema(self) -> str:
        return self.app.schema

    def base(self, entity: str = "work_request") -> str:
        return f"/runtime/apps/{self.app.code}/entities/{entity}/records"

    def record(self, record_id: str) -> str:
        return f"{self.base()}/{record_id}"

    def headers(self, who: str | AccountFixture) -> dict[str, str]:
        account = self.users[who] if isinstance(who, str) else who
        return user_token(account.id)

    async def call(
        self, who: str | AccountFixture, method: str, path: str, body: Any = None
    ) -> httpx.Response:
        return await self.client.request(
            method, path, params={"env": "test"}, headers=self.headers(who), json=body
        )

    async def create(self, who: str, **fields: Any) -> str:
        response = await self.call(who, "POST", self.base(), valid_work_request(**fields))
        assert response.status_code == 201, response.text
        return str(response.json()["data"]["id"])

    async def transition(
        self, who: str, record_id: str, code: str, body: Any = None
    ) -> httpx.Response:
        return await self.call(
            who, "POST", f"{self.record(record_id)}/transitions/{code}", body or {}
        )

    async def decide(
        self, who: str, record_id: str, decision: str, comment: str | None = None
    ) -> httpx.Response:
        body = {} if comment is None else {"comment": comment}
        return await self.call(who, "POST", f"{self.record(record_id)}/approval/{decision}", body)

    async def approvals(self, who: str, record_id: str) -> httpx.Response:
        return await self.call(who, "GET", f"{self.record(record_id)}/approvals")

    async def inbox(self, who: str) -> httpx.Response:
        return await self.call(who, "GET", f"/runtime/apps/{self.app.code}/inbox")

    async def state(self, record_id: str) -> str | None:
        [row] = await self.fetch("SELECT state FROM <s>work_request WHERE id = $1", record_id)
        return row["state"]  # type: ignore[no-any-return]

    def _qualify(self, query: str) -> str:
        return query.replace("<s>", '"' + self.schema + '".')

    async def fetch(self, query: str, *args: object) -> list[asyncpg.Record]:
        converted = [uuid.UUID(a) if isinstance(a, str) and _is_uuid(a) else a for a in args]
        return await fetch_all(self.db.database_url, self._qualify(query), *converted)

    async def sql(self, query: str, *args: object) -> None:
        await execute(self.db.database_url, self._qualify(query), *args)

    async def instances(self, record_id: str) -> list[dict[str, Any]]:
        rows = await self.fetch(
            "SELECT * FROM <s>approval_instances WHERE record_id = $1 ORDER BY created_at",
            record_id,
        )
        return [dict(row) for row in rows]

    async def steps(self, instance_id: uuid.UUID) -> list[dict[str, Any]]:
        rows = await self.fetch(
            "SELECT * FROM <s>approval_steps WHERE instance_id = $1 "
            "ORDER BY seq, approver_group, approver_user_id",
            instance_id,
        )
        return [dict(row) for row in rows]

    async def history(self, record_id: str) -> list[dict[str, Any]]:
        rows = await self.fetch(
            "SELECT action, actor_id, from_state, to_state, changes, comment, transition, "
            "step_code FROM <s>record_history WHERE record_id = $1 ORDER BY id",
            record_id,
        )
        return [{**dict(row), "changes": json.loads(row["changes"])} for row in rows]

    async def outbox(self, record_id: str) -> list[dict[str, Any]]:
        """這筆記錄的應用事件（平台 `event_outbox` 的廣播事件，#68），依發生順序。"""
        rows = await fetch_all(
            self.db.database_url,
            "SELECT event_type, payload, project_id, actor_user_id, status FROM event_outbox "
            "WHERE target_flow_id IS NULL AND payload->>'record_id' = $1 "
            "ORDER BY occurred_at, created_at",
            record_id,
        )
        return [
            {
                "event_type": row["event_type"],
                "payload": json.loads(row["payload"]),
                "project_id": row["project_id"],
                "actor_user_id": row["actor_user_id"],
                "status": row["status"],
            }
            for row in rows
        ]

    async def deactivate(self, who: str) -> None:
        await self.sql("UPDATE users SET status = 'disabled' WHERE id = $1", self.users[who].id)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


@asynccontextmanager
async def approval_world(
    runtime_db: RuntimeDb,
    redis_url: str,
    make_auth_client: ClientFactory,
    *,
    dsl_transform: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[ApprovalWorld]:
    url = runtime_db.database_url
    top = await create_department(url)
    parent = await create_department(url, parent_id=top)
    child = await create_department(url, parent_id=parent)
    other = await create_department(url)
    it = await create_department(url)
    async with make_auth_client() as api_client:
        app = await create_app_fixture(api_client, url)
    dsl = approval_dsl(app.code, dsl_transform)
    async with runtime_client(runtime_db, redis_url) as client:
        await deploy_crud(client, runtime_db, app, dsl)
        world = ApprovalWorld(
            runtime_db,
            client,
            app,
            {"T": top, "P": parent, "C": child, "X": other, "IT": it},
        )
        placements = {
            "a1": (parent, None),
            "a2": (child, None),
            "ax": (other, None),
            "pm": (parent, "manager"),
            "tm": (top, "manager"),
            "s1": (it, "it_staff"),
            "s2": (it, "it_staff"),
        }
        for name, (department, role) in placements.items():
            account = await create_user_in(url, department)
            world.users[name] = account
            if role is not None:
                await assign_role(url, app.application, role, user_id=account.id)
        await execute(
            url,
            "UPDATE departments SET manager_user_id = $1 WHERE id = $2",
            world.users["pm"].id,
            parent,
        )
        await execute(
            url,
            "UPDATE departments SET manager_user_id = $1 WHERE id = $2",
            world.users["tm"].id,
            top,
        )
        yield world
