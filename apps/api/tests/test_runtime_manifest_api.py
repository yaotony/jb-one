"""runtime manifest（#82）：`GET /runtime/apps/{code}/manifest?env=test`。

應用角色來源（指派、上層部門含下層、平台角色、DSL 預設角色）、可見性過濾、錯誤情形、
以及 Redis 失效通知讓快取立刻讀到新的測試版本。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis

from app.core.permissions import DEVELOPER, GENERAL_USER
from jb_one_runtime.contracts import INVALIDATION_CHANNEL
from tests.application_helpers import assign_role, disable_user, dsl_for, make_version
from tests.conftest import ClientFactory
from tests.project_helpers import create_department, create_user_in
from tests.runtime_helpers import (
    AppFixture,
    RuntimeDb,
    create_app_fixture,
    fetch_all,
    runtime_client,
    runtime_db,
    user_token,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


@dataclass
class World:
    db: RuntimeDb
    redis_url: str
    app: AppFixture
    parent: uuid.UUID
    child: uuid.UUID

    def path(self, code: str | None = None) -> str:
        return f"/runtime/apps/{code or self.app.code}/manifest"

    async def set_test_version(self, dsl: dict[str, Any]) -> uuid.UUID:
        return await make_version(
            self.db.database_url, self.app.application, dsl=dsl, as_test_version=True
        )

    async def user(self, department: uuid.UUID | None = None, *roles: str) -> uuid.UUID:
        account = await create_user_in(self.db.database_url, department or self.parent, *roles)
        return account.id


def without_default_role(code: str) -> dict[str, Any]:
    dsl = dsl_for(code)
    for role in dsl["roles"]:
        role.pop("default", None)
    return dsl


def menu_pages(manifest: dict[str, Any]) -> list[str]:
    pages: list[str] = []
    for item in manifest["menu"]:
        for child in item.get("children", [item]):
            pages.append(child["page"])
    return pages


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[World]:
    parent = await create_department(runtime_db.database_url)
    child = await create_department(runtime_db.database_url, parent_id=parent)
    async with make_auth_client() as api_client:
        app = await create_app_fixture(api_client, runtime_db.database_url)
    yield World(runtime_db, redis_url, app, parent, child)


async def get(
    world: World, user_id: uuid.UUID, *, lifespan: bool = False, code: str | None = None
) -> httpx.Response:
    async with runtime_client(world.db, world.redis_url, lifespan=lifespan) as client:
        return await client.get(
            world.path(code), params={"env": "test"}, headers=user_token(user_id)
        )


async def test_no_role_and_no_default_is_forbidden(world: World) -> None:
    await world.set_test_version(without_default_role(world.app.code))
    user = await world.user()

    response = await get(world, user)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "APP_ACCESS_DENIED"
    assert response.json()["error"]["message"] == "你沒有這個應用的使用權限"


async def test_dsl_default_role_applies_to_every_active_user(world: World) -> None:
    await world.set_test_version(dsl_for(world.app.code))
    user = await world.user(world.child, GENERAL_USER)

    response = await get(world, user)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [r["code"] for r in data["user"]["roles"]] == ["applicant"]
    assert data["environment"] == "test" and data["user"]["id"] == str(user)
    assert data["app"]["code"] == world.app.code
    assert data["version"]["version"] == 1 and data["version"]["dsl_version"] == "1.0"
    assert [e["code"] for e in data["entities"]] == ["work_request"]
    [entity] = data["entities"]
    assert entity["actions"] == ["create", "read", "update"] and entity["scope"] == "own"
    assert "deleted_at" not in [f["code"] for f in entity["system_fields"]]
    assert entity["initial_state"] == "draft"
    [row] = await fetch_all(
        world.db.database_url,
        "SELECT u.username, d.name FROM users u JOIN departments d ON d.id = u.department_id "
        "WHERE u.id = $1",
        user,
    )
    assert data["user"]["name"] == row["username"]  # D1：顯示名稱是 username
    assert data["user"]["department"] == {"id": str(world.child), "name": row["name"]}


async def test_ancestor_department_with_descendants_assignment(world: World) -> None:
    await world.set_test_version(without_default_role(world.app.code))
    await assign_role(
        world.db.database_url,
        world.app.application,
        "manager",
        department_id=world.parent,
        include_descendants=True,
    )
    in_child = await world.user(world.child, GENERAL_USER)
    in_parent = await world.user(world.parent, GENERAL_USER)

    for user in (in_child, in_parent):
        response = await get(world, user)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert [r["code"] for r in data["user"]["roles"]] == ["manager"]
        # manager 看得到 Dashboard 頁，看不到只給 applicant 的表單頁
        assert menu_pages(data) == [
            "request_list",
            "overview_dashboard",
            "department_report",
            "trend_report",
            "closed_report",
        ]
        assert "request_form" not in [p["code"] for p in data["pages"]]
        assert [d["code"] for d in data["dashboards"]] == ["overview"]


async def test_ancestor_department_without_descendants_is_forbidden(world: World) -> None:
    await world.set_test_version(without_default_role(world.app.code))
    await assign_role(
        world.db.database_url,
        world.app.application,
        "manager",
        department_id=world.parent,
        include_descendants=False,
    )
    in_child = await world.user(world.child, GENERAL_USER)
    in_parent = await world.user(world.parent, GENERAL_USER)

    assert (await get(world, in_child)).status_code == 403
    assert (await get(world, in_parent)).status_code == 200


async def test_platform_role_and_user_assignments(world: World) -> None:
    await world.set_test_version(without_default_role(world.app.code))
    await assign_role(
        world.db.database_url, world.app.application, "it_staff", platform_role_code=DEVELOPER
    )
    developer = await world.user(world.child, DEVELOPER)
    outsider = await world.user(world.child, GENERAL_USER)
    direct = await world.user(world.child, GENERAL_USER)
    await assign_role(world.db.database_url, world.app.application, "applicant", user_id=direct)

    response = await get(world, developer)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [r["code"] for r in data["user"]["roles"]] == ["it_staff"]
    assert menu_pages(data) == [
        "request_list",
        "overview_dashboard",
        "department_report",
        "trend_report",
        "closed_report",
    ]
    [entity] = data["entities"]
    assert entity["actions"] == ["read"] and entity["scope"] == "all"
    assert (await get(world, outsider)).status_code == 403
    direct_data = (await get(world, direct)).json()["data"]
    assert menu_pages(direct_data) == ["request_list", "request_form"]
    transitions = {t["code"] for t in direct_data["entities"][0]["transitions"]}
    assert "submit" in transitions and "assign" not in transitions


async def test_unknown_application_and_not_deployed_are_404(world: World) -> None:
    user = await world.user(world.child, GENERAL_USER)

    missing = await get(world, user, code=f"nope_{uuid.uuid4().hex[:8]}")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "APP_NOT_FOUND"

    not_deployed = await get(world, user)  # 還沒有測試版本
    assert not_deployed.status_code == 404
    assert not_deployed.json()["error"]["code"] == "APP_NOT_DEPLOYED"


async def test_disabled_user_is_unauthorized(world: World) -> None:
    await world.set_test_version(dsl_for(world.app.code))
    user = await world.user(world.child, GENERAL_USER)
    assert (await get(world, user)).status_code == 200
    await disable_user(world.db.database_url, user)

    response = await get(world, user)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert response.headers["www-authenticate"] == "Bearer"


def _v2_dsl(code: str) -> dict[str, Any]:
    dsl = dsl_for(code)
    dsl["entities"][0]["fields"].append({"code": "remark", "name": "備註", "type": "string"})
    return dsl


async def _subscribers(redis: Redis) -> int:
    counts = await redis.pubsub_numsub(INVALIDATION_CHANNEL)
    return int(counts[0][1]) if counts else 0


async def _wait_for_subscriber(redis_url: str) -> None:
    """等 runtime 的背景任務訂閱成功後才發第一個請求。

    訂閱成功時 runtime 會清空應用快取；如果第一個請求比訂閱早，快取會在測試中途被清掉而偶發失敗。
    numsub 變成 1 之後再等一小段，讓訂閱任務跑完 subscribe 之後的 clear()。
    """
    redis = Redis.from_url(redis_url, decode_responses=True)
    try:
        deadline = time.monotonic() + 5
        while await _subscribers(redis) < 1:
            assert time.monotonic() < deadline, "runtime 沒有訂閱失效通知"
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
    finally:
        await redis.aclose()


async def test_cache_keeps_old_version_without_publish(world: World, redis_url: str) -> None:
    await world.set_test_version(dsl_for(world.app.code))
    user = await world.user(world.child, GENERAL_USER)
    async with runtime_client(world.db, redis_url, lifespan=True) as client:
        await _wait_for_subscriber(redis_url)
        first = await client.get(world.path(), headers=user_token(user))
        assert first.json()["data"]["version"]["version"] == 1

        await world.set_test_version(_v2_dsl(world.app.code))
        await asyncio.sleep(0.5)

        second = await client.get(world.path(), headers=user_token(user))
        assert second.json()["data"]["version"]["version"] == 1  # 沒通知前仍是快取


async def test_publish_invalidates_cache_within_two_seconds(world: World, redis_url: str) -> None:
    await world.set_test_version(dsl_for(world.app.code))
    user = await world.user(world.child, GENERAL_USER)
    redis = Redis.from_url(redis_url, decode_responses=True)
    try:
        async with runtime_client(world.db, redis_url, lifespan=True) as client:
            await _wait_for_subscriber(redis_url)
            first = await client.get(world.path(), headers=user_token(user))
            assert first.json()["data"]["version"]["version"] == 1

            v2 = await world.set_test_version(_v2_dsl(world.app.code))
            message = json.dumps(
                {"code": world.app.code, "application_id": str(world.app.application_id)}
            )
            await redis.publish(INVALIDATION_CHANNEL, message)

            deadline = time.monotonic() + 2
            while True:
                response = await client.get(world.path(), headers=user_token(user))
                data = response.json()["data"]
                if data["version"]["version"] == 2:
                    break
                assert time.monotonic() < deadline, "發佈失效通知後 2 秒內沒讀到新版本"
                await asyncio.sleep(0.05)
            assert data["version"]["id"] == str(v2)
            field_codes = [f["code"] for f in data["entities"][0]["fields"]]
            assert "remark" in field_codes
    finally:
        await redis.aclose()
