"""Metadata Runtime 資料 CRUD（#83）整合測試的共用輔助。

- `crud_dsl(code)`：以 MVP 範例 DSL 為底的「MVP＋擴充」測試 DSL（MVP 範例沒有 reference、unique、
  pattern、delete、department_tree，所以測試用這份；不改 `packages/application-dsl` 的範例）。
- `crud_world(...)`：組織（上層部門 P、下層部門 C、另一個部門 X）、使用者與應用角色、部署好的
  測試版本，以及指向測試資料庫的 runtime client。
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import asyncpg
import httpx

from jb_one_dsl import load_dsl
from tests.application_helpers import assign_role, dsl_for, make_version
from tests.conftest import AccountFixture, ClientFactory
from tests.project_helpers import create_department, create_user_in
from tests.runtime_helpers import (
    AppFixture,
    RuntimeDb,
    create_app_fixture,
    execute,
    fetch_all,
    post_deploy,
    runtime_client,
    user_token,
)


def crud_dsl(code: str) -> dict[str, Any]:
    dsl = dsl_for(code)
    dsl["roles"].insert(
        2, {"code": "auditor", "name": "稽核", "description": "查看本部門的需求單。"}
    )
    work_request = next(e for e in dsl["entities"] if e["code"] == "work_request")
    work_request["fields"] += [
        {
            "code": "ticket_no",
            "name": "單號",
            "type": "string",
            "unique": True,
            "pattern": "^WR-[0-9]{4}$",
            "max_length": 7,
        },
        {"code": "requester_dept", "name": "申請單位", "type": "department"},
        {"code": "asset", "name": "相關資產", "type": "reference", "entity": "asset"},
        # `order` 是 SQL 保留字：欄位代碼是保留字時 SQLAlchemy 要自動加引號
        {"code": "order", "name": "順序", "type": "integer", "min": 1, "max": 10},
    ]
    dsl["entities"] += [
        {
            "code": "asset",
            "name": "資產",
            "soft_delete": True,
            "title_field": "name",
            "fields": [
                {
                    "code": "name",
                    "name": "名稱",
                    "type": "string",
                    "required": True,
                    "unique": True,
                    "max_length": 60,
                },
                {"code": "serial", "name": "序號", "type": "string", "pattern": "^SN-[0-9]+$"},
                {"code": "quantity", "name": "數量", "type": "integer", "min": 1, "max": 10},
                {"code": "price", "name": "單價", "type": "decimal", "scale": 2, "min": 0},
            ],
            "indexes": [{"fields": ["serial", "quantity"], "unique": True}],
        },
        {
            # 不做軟刪除：DELETE 會真的刪掉資料列（D11）
            "code": "memo",
            "name": "備忘",
            "soft_delete": False,
            "title_field": "body",
            "fields": [{"code": "body", "name": "內容", "type": "string", "required": True}],
        },
    ]
    dsl["pages"].append(
        {
            "code": "asset_list",
            "type": "list",
            "title": "資產列表",
            "entity": "asset",
            "columns": ["name", "serial", "quantity", "price", "created_at"],
            "filters": ["quantity", "price"],
            "search_fields": ["name", "serial"],
            "default_sort": {"field": "name", "direction": "asc"},
            "page_size": 5,
        }
    )
    dsl["permissions"] = [
        {
            "role": "applicant",
            "entity": "work_request",
            "actions": ["create", "read", "update", "delete"],
            "scope": "own",
        },
        {
            "role": "manager",
            "entity": "work_request",
            "actions": ["read"],
            "scope": "department_tree",
        },
        {"role": "auditor", "entity": "work_request", "actions": ["read"], "scope": "department"},
        {
            "role": "it_staff",
            "entity": "work_request",
            "actions": ["read", "update"],
            "scope": "all",
        },
        {"role": "applicant", "entity": "asset", "actions": ["create", "read"], "scope": "own"},
        {
            "role": "it_staff",
            "entity": "asset",
            "actions": ["create", "read", "update", "delete"],
            "scope": "all",
        },
        # memo 只有資訊部人員能用：其他人對它沒有任何權限（列表 403）
        {
            "role": "it_staff",
            "entity": "memo",
            "actions": ["create", "read", "delete"],
            "scope": "all",
        },
    ]
    load_dsl(copy.deepcopy(dsl))  # 必須通過 DSL 驗證
    return dsl


def valid_work_request(**overrides: Any) -> dict[str, Any]:
    """一份可以直接 POST 的 work_request（必填欄位都有）。"""
    body: dict[str, Any] = {
        "title": "新增報表",
        "category": "report",
        "description": "需要一份月報表",
        "estimated_hours": "12.5",
    }
    body.update(overrides)
    return body


async def deploy_crud(
    client: httpx.AsyncClient, db: RuntimeDb, app: AppFixture, dsl: dict[str, Any]
) -> uuid.UUID:
    """建立測試版本（`as_test_version=True`）並部署；部署結果必須是 `applied`。"""
    version_id = await make_version(db.database_url, app.application, dsl=dsl, as_test_version=True)
    response = await post_deploy(client, app.application_id, version_id)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "applied", response.text
    return version_id


@dataclass
class CrudWorld:
    db: RuntimeDb
    client: httpx.AsyncClient
    app: AppFixture
    parent: uuid.UUID  # P
    child: uuid.UUID  # C（P 的下層）
    other: uuid.UUID  # X
    users: dict[str, AccountFixture] = field(default_factory=dict)

    def base(self, entity: str = "work_request") -> str:
        return f"/runtime/apps/{self.app.code}/entities/{entity}/records"

    def directory(self, kind: str) -> str:
        return f"/runtime/apps/{self.app.code}/directory/{kind}"

    async def request(
        self,
        who: str | AccountFixture | None,
        method: str,
        path: str,
        *,
        params: Any = None,
        body: Any = None,
        raw: bytes | None = None,
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if who is not None:
            account = self.users[who] if isinstance(who, str) else who
            headers = user_token(account.id)
        query: Any = {"env": "test"} if params is None else params
        items = list(query.items() if isinstance(query, dict) else query)
        query = items if any(key == "env" for key, _ in items) else [("env", "test"), *items]
        if raw is not None:
            headers = {**headers, "Content-Type": "application/json"}
            return await self.client.request(
                method, path, params=query, headers=headers, content=raw
            )
        return await self.client.request(method, path, params=query, headers=headers, json=body)

    async def get(
        self, who: str | AccountFixture | None, path: str, params: Any = None
    ) -> httpx.Response:
        return await self.request(who, "GET", path, params=params)

    async def post(self, who: str | AccountFixture | None, path: str, body: Any) -> httpx.Response:
        return await self.request(who, "POST", path, body=body)

    async def patch(self, who: str | AccountFixture | None, path: str, body: Any) -> httpx.Response:
        return await self.request(who, "PATCH", path, body=body)

    async def delete(self, who: str | AccountFixture | None, path: str) -> httpx.Response:
        return await self.request(who, "DELETE", path)

    async def create(
        self,
        who: str | AccountFixture,
        body: dict[str, Any] | None = None,
        entity: str = "work_request",
    ) -> str:
        """建立一筆記錄並回傳 id（必須成功）。"""
        payload = valid_work_request() if body is None and entity == "work_request" else body
        response = await self.post(who, self.base(entity), payload)
        assert response.status_code == 201, response.text
        return str(response.json()["data"]["id"])

    async def create_asset(
        self, who: str | AccountFixture, name: str | None = None, **fields: Any
    ) -> str:
        body = {"name": name or f"資產-{uuid.uuid4().hex[:8]}", **fields}
        return await self.create(who, body, "asset")

    def _qualify(self, query: str) -> str:
        """把查詢裡的 `<s>` 換成應用 schema（`"app_xxx_test".`），讓測試能直接查實體表。"""
        return query.replace("<s>", '"' + self.app.schema + '".')

    async def sql(self, query: str, *args: object) -> None:
        await execute(self.db.database_url, self._qualify(query), *args)

    async def fetch(self, query: str, *args: object) -> list[asyncpg.Record]:
        return await fetch_all(self.db.database_url, self._qualify(query), *args)


@asynccontextmanager
async def crud_world(
    runtime_db: RuntimeDb,
    redis_url: str,
    make_auth_client: ClientFactory,
    *,
    dsl_transform: Any = None,
) -> AsyncIterator[CrudWorld]:
    """部署好測試 DSL 的世界。

    組織：P（上層）、C（P 的下層）、X；使用者：
    a1（P、applicant）、a2（C、applicant）、a3（X、applicant）、m（P、manager）、
    d（P、auditor）、s（X、it_staff）、ad（P、applicant＋auditor）。
    `dsl_transform(dsl)` 可以在部署前修改 DSL（例如拿掉 default 角色）。
    """
    url = runtime_db.database_url
    parent = await create_department(url)
    child = await create_department(url, parent_id=parent)
    other = await create_department(url)
    async with make_auth_client() as api_client:
        app = await create_app_fixture(api_client, url)
    dsl = crud_dsl(app.code)
    if dsl_transform is not None:
        dsl_transform(dsl)
    async with runtime_client(runtime_db, redis_url) as client:
        await deploy_crud(client, runtime_db, app, dsl)
        world = CrudWorld(runtime_db, client, app, parent, child, other)
        placements = {
            "a1": (parent, None),
            "a2": (child, None),
            "a3": (other, None),
            "m": (parent, "manager"),
            "d": (parent, "auditor"),
            "s": (other, "it_staff"),
            "ad": (parent, "auditor"),
        }
        for name, (department, role) in placements.items():
            account = await create_user_in(url, department)
            world.users[name] = account
            if role is not None:
                await assign_role(url, app.application, role, user_id=account.id)
        yield world
