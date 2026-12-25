"""Project 測試的共用輔助：建立部門樹、把使用者放進部門、以不同身分呼叫 API。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Department, Organization, User
from tests.auth_helpers import access_token_of, bearer, login
from tests.conftest import AccountFixture, create_user

PROJECTS = "/api/v1/projects"
SUMMARY = "/api/v1/dashboard/summary"


async def create_department(database_url: str, *, parent_id: uuid.UUID | None = None) -> uuid.UUID:
    """在預設組織下建立一個部門（code 為隨機值）。"""
    suffix = uuid.uuid4().hex[:10]
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            organization_id = await conn.scalar(select(Organization.id).limit(1))
            assert organization_id is not None, "找不到組織，請先執行 seed"
            department_id = await conn.scalar(
                insert(Department)
                .values(
                    organization_id=organization_id,
                    parent_id=parent_id,
                    name=f"測試部門 {suffix}",
                    code=f"t{suffix}",
                )
                .returning(Department.id)
            )
    finally:
        await engine.dispose()
    assert isinstance(department_id, uuid.UUID)
    return department_id


async def create_user_in(
    database_url: str, department_id: uuid.UUID, *roles: str
) -> AccountFixture:
    user = await create_user(database_url, roles=roles)
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(User).where(User.id == user.id).values(department_id=department_id)
            )
    finally:
        await engine.dispose()
    return user


@dataclass
class Actor:
    account: AccountFixture
    client: httpx.AsyncClient
    headers: dict[str, str]

    @property
    def id(self) -> uuid.UUID:
        return self.account.id

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.client.get(path, headers=self.headers, params=params or None)

    async def post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        return await self.client.post(path, headers=self.headers, json=body)

    async def put(self, path: str, body: dict[str, Any]) -> httpx.Response:
        return await self.client.put(path, headers=self.headers, json=body)

    async def patch(self, path: str, body: dict[str, Any]) -> httpx.Response:
        return await self.client.patch(path, headers=self.headers, json=body)

    async def delete(self, path: str) -> httpx.Response:
        return await self.client.delete(path, headers=self.headers)

    async def list_ids(self, **params: Any) -> set[str]:
        response = await self.get(PROJECTS, page_size=100, **params)
        assert response.status_code == 200, response.text
        return {item["id"] for item in response.json()["data"]}


async def sign_in(client: httpx.AsyncClient, account: AccountFixture) -> Actor:
    response = await login(client, account)
    assert response.status_code == 200, response.text
    return Actor(account, client, bearer(access_token_of(response)))


async def make_project(actor: Actor, name: str = "測試專案", **extra: Any) -> dict[str, Any]:
    response = await actor.post(PROJECTS, {"name": name, **extra})
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def add_member(
    owner: Actor, project_id: str, member: AccountFixture, role: str = "member"
) -> httpx.Response:
    return await owner.post(
        f"{PROJECTS}/{project_id}/members", {"user_id": str(member.id), "role": role}
    )
