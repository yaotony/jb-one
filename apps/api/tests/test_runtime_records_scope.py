"""資料列範圍（#83）：own／department／department_tree／all 的讀取矩陣、多角色聯集、
update／delete 各自的範圍，以及範圍外與不存在的 id 回應完全相同。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest

from tests.conftest import ClientFactory
from tests.runtime_crud_helpers import CrudWorld, crud_world, valid_work_request
from tests.runtime_helpers import RuntimeDb, runtime_db

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[CrudWorld]:
    async with crud_world(runtime_db, redis_url, make_auth_client) as w:
        yield w


async def listed(world: CrudWorld, who: str) -> dict[str, dict[str, object]]:
    response = await world.get(who, world.base(), {"page_size": 100})
    assert response.status_code == 200, response.text
    return {r["id"]: r for r in response.json()["data"]}


async def seed(world: CrudWorld) -> dict[str, str]:
    """a1（P）、a2（C）、a3（X）各建一筆。"""
    return {
        "r1": await world.create("a1", valid_work_request(title="P 的需求")),
        "r2": await world.create("a2", valid_work_request(title="C 的需求")),
        "r3": await world.create("a3", valid_work_request(title="X 的需求")),
    }


# 誰看得到哪幾筆：own（a1、a2、a3）、department_tree（m：P＋C）、department（d：只有 P）、all（s）
VISIBLE = {
    "a1": {"r1"},
    "a2": {"r2"},
    "a3": {"r3"},
    "m": {"r1", "r2"},
    "d": {"r1"},
    "s": {"r1", "r2", "r3"},
}


async def test_read_scope_matrix(world: CrudWorld) -> None:
    ids = await seed(world)

    for who, visible in VISIBLE.items():
        rows = await listed(world, who)
        assert set(rows) == {ids[name] for name in visible}, who
        for name, record_id in ids.items():
            detail = await world.get(who, f"{world.base()}/{record_id}")
            history = await world.get(who, f"{world.base()}/{record_id}/history")
            expected = 200 if name in visible else 404
            assert detail.status_code == expected, (who, name, detail.text)
            assert history.status_code == expected, (who, name, history.text)
        response = await world.get(who, world.base(), {"page_size": 100})
        assert response.json()["meta"]["total"] == len(visible)


async def test_out_of_scope_404_is_identical_to_missing_id(world: CrudWorld) -> None:
    ids = await seed(world)
    missing = str(uuid.uuid4())

    for method, suffix in (("GET", ""), ("GET", "/history"), ("PATCH", ""), ("DELETE", "")):
        hidden = await world.request(
            "a1", method, f"{world.base()}/{ids['r3']}{suffix}", body={"title": "x"}
        )
        absent = await world.request(
            "a1", method, f"{world.base()}/{missing}{suffix}", body={"title": "x"}
        )
        assert hidden.status_code == absent.status_code == 404, (method, suffix)
        assert hidden.json() == absent.json(), (method, suffix)
        assert hidden.json()["error"]["code"] == "NOT_FOUND"


async def test_multiple_roles_get_the_union_of_scopes(world: CrudWorld) -> None:
    """ad 是 applicant（own）＋auditor（department）：兩種範圍的記錄都看得到（聯集）。"""
    ids = await seed(world)
    own_elsewhere = await world.create("ad", valid_work_request(title="ad 在 P 建立"))
    # 把 ad 調到 X 之後再建一筆，再調回 P：這筆「自己建立、但在別的部門」
    ad_id = world.users["ad"].id
    await world.sql("UPDATE users SET department_id = $1 WHERE id = $2", world.other, ad_id)
    elsewhere = await world.create("ad", valid_work_request(title="ad 在 X 建立"))
    await world.sql("UPDATE users SET department_id = $1 WHERE id = $2", world.parent, ad_id)

    rows = await listed(world, "ad")

    # own：ad 自己建立的兩筆（含別的部門那筆）；department：P 的 a1 的那筆；不含 C、X 其他人的
    assert set(rows) == {own_elsewhere, elsewhere, ids["r1"]}
    assert rows[elsewhere]["actions"] == ["update", "delete"]
    assert rows[ids["r1"]]["actions"] == []  # auditor 只有 read


async def test_manager_sees_descendants_but_cannot_modify(world: CrudWorld) -> None:
    ids = await seed(world)

    detail = await world.get("m", f"{world.base()}/{ids['r2']}")
    assert detail.status_code == 200
    assert detail.json()["data"]["actions"] == []
    patch = await world.patch("m", f"{world.base()}/{ids['r2']}", {"title": "改"})
    assert patch.status_code == 403 and patch.json()["error"]["code"] == "FORBIDDEN"
    delete = await world.delete("m", f"{world.base()}/{ids['r2']}")
    assert delete.status_code == 403 and delete.json()["error"]["code"] == "FORBIDDEN"
    # X 的資料不在讀取範圍：404（不是 403）
    assert (
        await world.patch("m", f"{world.base()}/{ids['r3']}", {"title": "改"})
    ).status_code == 404


async def test_it_staff_can_update_others_but_not_delete(world: CrudWorld) -> None:
    ids = await seed(world)

    patch = await world.patch("s", f"{world.base()}/{ids['r1']}", {"title": "資訊部改的"})
    assert patch.status_code == 200, patch.text
    assert patch.json()["data"]["values"]["title"] == "資訊部改的"
    assert patch.json()["data"]["actions"] == ["update"]
    delete = await world.delete("s", f"{world.base()}/{ids['r1']}")
    assert delete.status_code == 403 and delete.json()["error"]["code"] == "FORBIDDEN"


async def test_actions_per_record(world: CrudWorld) -> None:
    ids = await seed(world)

    assert (await listed(world, "a1"))[ids["r1"]]["actions"] == ["update", "delete"]
    s_rows = await listed(world, "s")
    assert {rid: row["actions"] for rid, row in s_rows.items()} == {
        ids["r1"]: ["update"],
        ids["r2"]: ["update"],
        ids["r3"]: ["update"],
    }
    assert (await listed(world, "m"))[ids["r1"]]["actions"] == []
    assert (await listed(world, "d"))[ids["r1"]]["actions"] == []


async def test_user_without_any_permission_on_the_entity_gets_403(world: CrudWorld) -> None:
    """memo 只有 it_staff 有權限：其他人的列表、明細、新增、修改、刪除都是 403。"""
    memo = await world.create("s", {"body": "備忘"}, "memo")
    for who in ("a1", "m", "d"):
        assert (await world.get(who, world.base("memo"))).status_code == 403
        assert (await world.get(who, f"{world.base('memo')}/{memo}")).status_code == 403
        assert (await world.post(who, world.base("memo"), {"body": "x"})).status_code == 403
        assert (await world.patch(who, f"{world.base('memo')}/{memo}", {})).status_code == 403
        assert (await world.delete(who, f"{world.base('memo')}/{memo}")).status_code == 403
    response = await world.get("a1", world.base("memo"))
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_department_scope_follows_the_users_current_department(world: CrudWorld) -> None:
    """department 以使用者「目前」的部門判斷；created_department_id 是建立當下的部門。"""
    ids = await seed(world)
    assert set(await listed(world, "d")) == {ids["r1"]}

    await world.sql(
        "UPDATE users SET department_id = $1 WHERE id = $2", world.other, world.users["d"].id
    )

    assert set(await listed(world, "d")) == {ids["r3"]}
