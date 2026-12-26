"""名錄（#83）：`GET /runtime/apps/{code}/directory/users`、`/departments`。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from tests.application_helpers import disable_user
from tests.conftest import ClientFactory
from tests.runtime_crud_helpers import CrudWorld, crud_world
from tests.runtime_helpers import RuntimeDb, runtime_db

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[CrudWorld]:
    async with crud_world(runtime_db, redis_url, make_auth_client) as w:
        yield w


async def department_name(world: CrudWorld, department_id: uuid.UUID) -> str:
    [row] = await world.fetch("SELECT name FROM public.departments WHERE id = $1", department_id)
    return str(row["name"])


async def search(world: CrudWorld, who: str = "a1", **params: Any) -> list[dict[str, Any]]:
    response = await world.get(who, world.directory("users"), params)
    assert response.status_code == 200, response.text
    data: list[dict[str, Any]] = response.json()["data"]
    return data


async def test_user_entries_have_only_the_four_keys(world: CrudWorld) -> None:
    a2 = world.users["a2"]

    [entry] = await search(world, q=a2.employee_no)

    assert set(entry) == {"id", "name", "employee_no", "department"}
    assert entry == {
        "id": str(a2.id),
        "name": a2.username,  # D1：顯示名稱就是 username
        "employee_no": a2.employee_no,
        "department": {"id": str(world.child), "name": await department_name(world, world.child)},
    }
    assert a2.email.lower() not in str(entry).lower()


async def test_disabled_users_are_excluded(world: CrudWorld) -> None:
    target = world.users["a3"]
    assert [e["id"] for e in await search(world, q=target.employee_no)] == [str(target.id)]

    await disable_user(world.db.database_url, target.id)

    assert await search(world, q=target.employee_no) == []


async def test_search_by_username_or_employee_no_and_escapes_wildcards(world: CrudWorld) -> None:
    a1, a2 = world.users["a1"], world.users["a2"]

    by_name = await search(world, q=a1.username.upper())
    assert [e["id"] for e in by_name] == [str(a1.id)]
    assert [e["id"] for e in await search(world, q="  " + a2.employee_no + "  ")] == [str(a2.id)]
    # `%`、`_` 不是萬用字元（username 是 user_<hex>，含底線）
    assert await search(world, q="%") == []
    assert await search(world, q="user%") == []
    assert await search(world, q="u_er_") == []
    assert len(await search(world, q="user_")) >= 7


async def test_department_filter_and_ordering(world: CrudWorld) -> None:
    in_parent = await search(world, department_id=str(world.parent), limit=50)
    ids = {e["id"] for e in in_parent}
    assert {str(world.users[n].id) for n in ("a1", "m", "d", "ad")} <= ids
    assert all(e["department"]["id"] == str(world.parent) for e in in_parent)
    assert [e["name"] for e in in_parent] == sorted(e["name"] for e in in_parent)
    assert await search(world, department_id=str(uuid.uuid4())) == []


async def test_limit_default_and_maximum(world: CrudWorld) -> None:
    assert len(await search(world, limit=2)) == 2
    assert len(await search(world)) <= 20
    for bad in ("0", "51", "abc", "-1"):
        response = await world.get("a1", world.directory("users"), {"limit": bad})
        assert response.status_code == 422, bad
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_invalid_parameters_are_422(world: CrudWorld) -> None:
    bad_department = await world.get("a1", world.directory("users"), {"department_id": "nope"})
    assert bad_department.status_code == 422
    assert bad_department.json()["error"]["details"][0]["field"] == "department_id"
    too_long = await world.get("a1", world.directory("users"), {"q": "x" * 101})
    assert too_long.status_code == 422
    nul = await world.get("a1", world.directory("users"), {"q": "a\x00b"})
    assert nul.status_code == 422


async def test_requires_token_and_env_test(world: CrudWorld) -> None:
    assert (await world.get(None, world.directory("users"))).status_code == 401
    assert (await world.get(None, world.directory("departments"))).status_code == 401
    wrong = await world.request("a1", "GET", world.directory("users"), params={"env": "prod"})
    assert wrong.status_code == 422


async def test_user_without_any_app_role_is_forbidden(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    def no_default_role(dsl: dict[str, Any]) -> None:
        for role in dsl["roles"]:
            role.pop("default", None)

    async with crud_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=no_default_role
    ) as w:
        for kind in ("users", "departments"):
            response = await w.get("a1", w.directory(kind))
            assert response.status_code == 403, response.text
            assert response.json()["error"]["code"] == "APP_ACCESS_DENIED"
        # 有被指派角色的人可以
        assert (await w.get("m", w.directory("users"))).status_code == 200
        assert (await w.get("m", w.directory("departments"))).status_code == 200


async def test_departments_have_depth_and_depth_first_order(world: CrudWorld) -> None:
    response = await world.get("a1", world.directory("departments"))

    assert response.status_code == 200, response.text
    departments = response.json()["data"]
    assert all(set(d) == {"id", "name", "parent_id", "depth"} for d in departments)
    index = {d["id"]: i for i, d in enumerate(departments)}
    by_id = {d["id"]: d for d in departments}
    parent, child, other = (str(world.parent), str(world.child), str(world.other))
    assert by_id[parent]["parent_id"] is None and by_id[parent]["depth"] == 0
    assert by_id[child]["parent_id"] == parent and by_id[child]["depth"] == 1
    assert by_id[other]["depth"] == 0
    # 深度優先：下層緊接在上層之後
    assert index[child] == index[parent] + 1
    # 每個部門都排在它的上層之後，depth = 上層 depth + 1
    for item in departments:
        if item["parent_id"] is not None:
            assert index[item["parent_id"]] < index[item["id"]]
            assert item["depth"] == by_id[item["parent_id"]]["depth"] + 1
