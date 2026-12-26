"""資料 CRUD（#83）：新增、明細、修改、刪除、異動紀錄、列表的篩選／排序／搜尋／分頁。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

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


async def history_rows(world: CrudWorld, record_id: str) -> list[dict[str, Any]]:
    rows = await world.fetch(
        "SELECT action, actor_id, from_state, to_state, changes FROM <s>record_history "
        "WHERE record_id = $1 ORDER BY id",
        uuid.UUID(record_id),
    )
    return [{**dict(row), "changes": json.loads(row["changes"])} for row in rows]


async def department_name(world: CrudWorld, department_id: uuid.UUID) -> str:
    [row] = await world.fetch("SELECT name FROM departments WHERE id = $1", department_id)
    return str(row["name"])


def detail_errors(response: Any) -> list[tuple[str, str]]:
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    return [(d["field"], d["code"]) for d in response.json()["error"]["details"]]


# ---- 新增與明細 ----


async def test_create_fills_system_fields_defaults_and_display(world: CrudWorld) -> None:
    assignee = world.users["a2"]

    response = await world.post(
        "a1",
        world.base(),
        valid_work_request(assignee=str(assignee.id), expected_date="2027-01-10"),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["success"] is True
    record = body["data"]
    values = record["values"]
    a1 = world.users["a1"]
    assert values["state"] == "draft"  # approval 的 initial_state
    assert values["created_by"] == str(a1.id)
    assert values["created_department_id"] == str(world.parent)
    assert values["priority"] == "normal" and values["progress"] == 0  # 預設值
    assert values["estimated_hours"] == "12.5" and values["expected_date"] == "2027-01-10"
    assert values["assignee"] == str(assignee.id) and values["closed_at"] is None
    assert values["created_at"].endswith("+00:00") and values["updated_at"].endswith("+00:00")
    assert "deleted_at" not in values and "id" not in values
    assert record["display"]["created_by"] == a1.username
    assert record["display"]["created_department_id"] == await department_name(world, world.parent)
    assert record["display"]["assignee"] == assignee.username
    assert record["actions"] == ["update", "delete"]


async def test_create_records_history_with_values(world: CrudWorld) -> None:
    record_id = await world.create("a1", valid_work_request(title="歷史", progress=5))

    [row] = await history_rows(world, record_id)

    assert row["action"] == "create" and row["actor_id"] == world.users["a1"].id
    assert row["from_state"] is None and row["to_state"] == "draft"
    assert row["changes"]["title"] == {"from": None, "to": "歷史"}
    assert row["changes"]["estimated_hours"] == {"from": None, "to": "12.5"}
    assert row["changes"]["progress"] == {"from": None, "to": 5}
    assert "closed_at" not in row["changes"]  # 只列非 null 的自訂欄位


async def test_create_without_read_permission_still_returns_the_record(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    def create_only(dsl: dict[str, Any]) -> None:
        for permission in dsl["permissions"]:
            if permission["entity"] == "asset" and permission["role"] == "applicant":
                permission["actions"] = ["create"]

    async with crud_world(runtime_db, redis_url, make_auth_client, dsl_transform=create_only) as w:
        response = await w.post("a1", w.base("asset"), {"name": "只能新增"})

        assert response.status_code == 201, response.text
        assert response.json()["data"]["values"]["name"] == "只能新增"
        assert (await w.get("a1", w.base("asset"))).status_code == 403


async def test_get_record_detail(world: CrudWorld) -> None:
    record_id = await world.create("a1")

    response = await world.get("a1", f"{world.base()}/{record_id}")

    assert response.status_code == 200
    assert response.json()["data"]["id"] == record_id
    assert response.json()["data"]["values"]["title"] == "新增報表"


@pytest.mark.parametrize(
    ("method", "suffix"),
    [("GET", ""), ("PATCH", ""), ("DELETE", ""), ("GET", "/history")],
)
async def test_invalid_uuid_is_404(world: CrudWorld, method: str, suffix: str) -> None:
    response = await world.request("a1", method, f"{world.base()}/not-a-uuid{suffix}", body={})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_unknown_entity_is_404(world: CrudWorld) -> None:
    response = await world.get("a1", world.base("nothing"))

    assert response.status_code == 404
    assert response.json()["error"] == {
        "code": "NOT_FOUND",
        "message": "找不到這個資料類型",
        "details": [],
    }
    for method in ("POST", "PATCH", "DELETE"):
        path = world.base("nothing") + ("" if method == "POST" else f"/{uuid.uuid4()}")
        assert (await world.request("a1", method, path, body={})).status_code == 404


async def test_requires_token_env_test_and_known_app(world: CrudWorld) -> None:
    assert (await world.get(None, world.base())).status_code == 401
    wrong_env = await world.request("a1", "GET", world.base(), params={"env": "prod"})
    assert wrong_env.status_code == 422
    missing_app = await world.get("a1", "/runtime/apps/no_such_app/entities/x/records")
    assert missing_app.status_code == 404
    assert missing_app.json()["error"]["code"] == "APP_NOT_FOUND"


async def test_invalid_json_body_is_422(world: CrudWorld) -> None:
    not_object = await world.post("a1", world.base(), ["x"])
    assert detail_errors(not_object) == [("_record", "invalid_type")]
    broken = await world.request("a1", "POST", world.base(), raw=b"{not json")
    assert detail_errors(broken) == [("_record", "invalid_type")]


# ---- 修改 ----


async def test_patch_changes_only_given_fields_and_updates_updated_at(world: CrudWorld) -> None:
    record_id = await world.create("a1", valid_work_request(title="原標題", progress=10))
    before = (await world.get("a1", f"{world.base()}/{record_id}")).json()["data"]["values"]

    response = await world.patch(
        "a1", f"{world.base()}/{record_id}", {"title": "新標題", "progress": 10}
    )

    assert response.status_code == 200, response.text
    values = response.json()["data"]["values"]
    assert values["title"] == "新標題" and values["progress"] == 10
    assert values["category"] == before["category"]
    assert values["updated_at"] > before["updated_at"]
    assert values["created_at"] == before["created_at"]
    rows = await history_rows(world, record_id)
    assert [r["action"] for r in rows] == ["create", "update"]
    assert rows[1]["changes"] == {
        "title": {"from": "原標題", "to": "新標題"}
    }  # progress 沒變，不列
    assert rows[1]["from_state"] == rows[1]["to_state"] == "draft"


async def test_patch_without_changes_writes_nothing(world: CrudWorld) -> None:
    record_id = await world.create("a1", valid_work_request(title="不變", estimated_hours="3.0"))
    before = (await world.get("a1", f"{world.base()}/{record_id}")).json()["data"]["values"]

    response = await world.patch(
        "a1",
        f"{world.base()}/{record_id}",
        {"title": "不變", "estimated_hours": 3, "assignee": None},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["values"]["updated_at"] == before["updated_at"]
    assert [r["action"] for r in await history_rows(world, record_id)] == ["create"]


async def test_patch_can_clear_optional_field(world: CrudWorld) -> None:
    record_id = await world.create("a1", valid_work_request(assignee=str(world.users["a2"].id)))

    response = await world.patch("a1", f"{world.base()}/{record_id}", {"assignee": ""})

    data = response.json()["data"]
    assert data["values"]["assignee"] is None and data["display"]["assignee"] is None
    rows = await history_rows(world, record_id)
    assert rows[-1]["changes"]["assignee"] == {"from": str(world.users["a2"].id), "to": None}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"created_by": str(uuid.uuid4())}, [("created_by", "not_allowed")]),
        ({"state": "closed"}, [("state", "not_allowed")]),
        (
            {"id": str(uuid.uuid4()), "created_at": "2020-01-01T00:00:00Z", "deleted_at": None},
            [("id", "not_allowed"), ("created_at", "not_allowed"), ("deleted_at", "not_allowed")],
        ),
        ({"whatever": 1}, [("whatever", "unknown_field")]),
    ],
)
async def test_patch_rejects_system_and_unknown_fields(
    world: CrudWorld, body: dict[str, Any], expected: list[tuple[str, str]]
) -> None:
    record_id = await world.create("a1")

    response = await world.patch("a1", f"{world.base()}/{record_id}", body)

    assert detail_errors(response) == expected
    assert [r["action"] for r in await history_rows(world, record_id)] == ["create"]


async def test_non_editable_state_blocks_patch_and_delete(world: CrudWorld) -> None:
    record_id = await world.create("a1")
    await world.sql(
        "UPDATE <s>work_request SET state = 'pending_manager' WHERE id = $1",
        uuid.UUID(record_id),
    )

    for who in ("a1", "s"):
        patch = await world.patch(who, f"{world.base()}/{record_id}", {"title": "改"})
        assert patch.status_code == 409, patch.text
        assert patch.json()["error"]["code"] == "RECORD_NOT_EDITABLE"
    delete = await world.delete("a1", f"{world.base()}/{record_id}")
    assert delete.status_code == 409 and delete.json()["error"]["code"] == "RECORD_NOT_EDITABLE"
    detail = (await world.get("a1", f"{world.base()}/{record_id}")).json()["data"]
    assert detail["actions"] == []  # actions 考慮 editable
    # 沒有簽核流程的實體不受限制（asset 沒有 approval）
    asset = await world.create_asset("s")
    assert (
        await world.patch("s", f"{world.base('asset')}/{asset}", {"quantity": 2})
    ).status_code == 200


async def test_null_state_is_editable_for_records_created_before_approvals(
    world: CrudWorld,
) -> None:
    """實體後來才加簽核流程時，舊記錄的 state 是 NULL：視為可編輯（PATCH、DELETE 都可以）。"""
    record_id = await world.create("a1")
    await world.sql("UPDATE <s>work_request SET state = NULL WHERE id = $1", uuid.UUID(record_id))

    detail = (await world.get("a1", f"{world.base()}/{record_id}")).json()["data"]
    assert detail["values"]["state"] is None
    assert detail["actions"] == ["update", "delete"]
    patch = await world.patch("a1", f"{world.base()}/{record_id}", {"title": "舊記錄"})
    assert patch.status_code == 200, patch.text
    assert patch.json()["data"]["values"]["state"] is None  # PATCH 不會補上 state
    delete = await world.delete("a1", f"{world.base()}/{record_id}")
    assert delete.status_code == 200, delete.text


async def test_permission_errors_come_before_not_editable(world: CrudWorld) -> None:
    record_id = await world.create("a1")
    await world.sql(
        "UPDATE <s>work_request SET state = 'closed' WHERE id = $1",
        uuid.UUID(record_id),
    )

    # 範圍外 → 404；沒有 delete 權限 → 403；兩者都比 409 優先
    assert (await world.delete("a3", f"{world.base()}/{record_id}")).status_code == 404
    assert (await world.delete("s", f"{world.base()}/{record_id}")).status_code == 403


# ---- 刪除與異動紀錄 ----


async def test_soft_delete_hides_record_but_keeps_history(world: CrudWorld) -> None:
    record_id = await world.create("a1", valid_work_request(title="要刪除"))
    await world.patch("a1", f"{world.base()}/{record_id}", {"title": "改過了"})

    response = await world.delete("a1", f"{world.base()}/{record_id}")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["id"] == record_id and data["deleted_at"].endswith("+00:00")
    listing = await world.get("a1", world.base())
    assert listing.json()["data"] == [] and listing.json()["meta"]["total"] == 0
    assert (await world.get("a1", f"{world.base()}/{record_id}")).status_code == 404
    assert (await world.get("a1", f"{world.base()}/{record_id}/history")).status_code == 404
    assert (await world.get("s", f"{world.base()}/{record_id}")).status_code == 404
    again = await world.delete("a1", f"{world.base()}/{record_id}")
    assert again.status_code == 404
    [row] = await world.fetch(
        "SELECT deleted_at FROM <s>work_request WHERE id = $1",
        uuid.UUID(record_id),
    )
    assert row["deleted_at"] is not None  # 資料列保留
    rows = await history_rows(world, record_id)
    assert [r["action"] for r in rows] == ["create", "update", "delete"]
    assert rows[0]["changes"]["title"] == {"from": None, "to": "要刪除"}
    assert rows[1]["changes"]["title"] == {"from": "要刪除", "to": "改過了"}
    assert rows[2]["changes"] == {} and rows[2]["from_state"] == "draft"


async def test_hard_delete_when_soft_delete_is_false(world: CrudWorld) -> None:
    memo = await world.create("s", {"body": "會被真的刪掉"}, "memo")

    response = await world.delete("s", f"{world.base('memo')}/{memo}")

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"id": memo, "deleted_at": None}
    assert (
        await world.fetch(
            "SELECT 1 FROM <s>memo WHERE id = $1",
            uuid.UUID(memo),
        )
        == []
    )
    assert [r["action"] for r in await history_rows(world, memo)] == ["create", "delete"]
    assert (await world.get("s", f"{world.base('memo')}/{memo}")).status_code == 404


async def test_history_endpoint_format_and_displays(world: CrudWorld) -> None:
    a1, a2 = world.users["a1"], world.users["a2"]
    asset = await world.create_asset("a1", "筆電")
    record_id = await world.create("a1", valid_work_request(title="舊"))
    await world.patch(
        "a1",
        f"{world.base()}/{record_id}",
        {"title": "新", "assignee": str(a2.id), "asset": asset, "requester_dept": str(world.child)},
    )

    response = await world.get("a1", f"{world.base()}/{record_id}/history")

    assert response.status_code == 200, response.text
    create, update = response.json()["data"]
    assert create["action"] == "create" and create["actor"] == {
        "id": str(a1.id),
        "name": a1.username,
    }
    assert create["from_state"] is None and create["to_state"] == "draft"
    assert create["comment"] is None and create["created_at"].endswith("+00:00")
    assert isinstance(create["id"], int) and create["id"] < update["id"]
    assert {
        "field": "title",
        "from": None,
        "to": "舊",
        "from_display": None,
        "to_display": None,
    } in create["changes"]
    changes = {c["field"]: c for c in update["changes"]}
    assert update["action"] == "update" and update["from_state"] == update["to_state"] == "draft"
    assert changes["title"] == {
        "field": "title",
        "from": "舊",
        "to": "新",
        "from_display": None,
        "to_display": None,
    }
    assert (
        changes["assignee"]["to_display"] == a2.username
        and changes["assignee"]["from_display"] is None
    )
    assert changes["asset"]["to"] == asset and changes["asset"]["to_display"] == "筆電"
    assert changes["requester_dept"]["to_display"] == await department_name(world, world.child)
    # 依 DSL 欄位順序
    assert [c["field"] for c in update["changes"]] == [
        "title",
        "assignee",
        "requester_dept",
        "asset",
    ]


async def test_history_reference_display_respects_scope(world: CrudWorld) -> None:
    asset = await world.create_asset("a1", "私人資產")
    record_id = await world.create("a1", valid_work_request(asset=asset))
    # 資產變成別人的（a1 看不到）
    await world.sql(
        "UPDATE <s>asset SET created_by = $1 WHERE id = $2",
        world.users["a3"].id,
        uuid.UUID(asset),
    )

    response = await world.get("a1", f"{world.base()}/{record_id}/history")

    [create] = response.json()["data"]
    change = next(c for c in create["changes"] if c["field"] == "asset")
    assert change["to"] == asset and change["to_display"] is None


# ---- reference 的顯示名稱 ----


async def test_reference_display_and_scope(world: CrudWorld) -> None:
    asset = await world.create_asset("a1", "我的資產")
    record_id = await world.create("a1", valid_work_request(asset=asset))

    detail = (await world.get("a1", f"{world.base()}/{record_id}")).json()["data"]
    assert detail["values"]["asset"] == asset and detail["display"]["asset"] == "我的資產"
    # it_staff 對 asset 是 all：看得到
    staff = (await world.get("s", f"{world.base()}/{record_id}")).json()["data"]
    assert staff["display"]["asset"] == "我的資產"

    # 資產變成別人的 → a1 讀不到它，display 為 null（值還在）
    await world.sql(
        "UPDATE <s>asset SET created_by = $1 WHERE id = $2",
        world.users["a3"].id,
        uuid.UUID(asset),
    )
    hidden = (await world.get("a1", f"{world.base()}/{record_id}")).json()["data"]
    assert hidden["values"]["asset"] == asset and hidden["display"]["asset"] is None
    listed = (await world.get("a1", world.base())).json()["data"][0]
    assert listed["display"]["asset"] is None

    # 資產被刪除 → 所有人都是 null
    deleted = await world.delete("s", f"{world.base('asset')}/{asset}")
    assert deleted.status_code == 200
    gone = (await world.get("s", f"{world.base()}/{record_id}")).json()["data"]
    assert gone["display"]["asset"] is None


# ---- 列表：篩選、排序、搜尋、分頁 ----


async def seed_assets(world: CrudWorld) -> None:
    rows = [
        ("alpha", "SN-1", 1, "10.50"),
        ("bravo", "SN-2", 2, "20"),
        ("charlie", "SN-3", 3, "30.25"),
        ("delta", "SN-4", 4, "40"),
        ("echo", "SN-5", 5, "50"),
        ("foxtrot", "SN-6", 6, "60"),
        ("100%_off", "SN-7", 7, "70"),
    ]
    for name, serial, quantity, price in rows:
        await world.create_asset("s", name, serial=serial, quantity=quantity, price=price)


def names(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [r["values"]["name"] for r in response.json()["data"]]


async def test_list_page_defaults_sort_and_pagination(world: CrudWorld) -> None:
    await seed_assets(world)

    first = await world.get("s", world.base("asset"), {"list_page": "asset_list"})
    second = await world.get("s", world.base("asset"), {"list_page": "asset_list", "page": 2})

    # asset_list 的 default_sort 是 name asc、page_size 5
    assert names(first) == ["100%_off", "alpha", "bravo", "charlie", "delta"]
    assert first.json()["meta"] == {"page": 1, "page_size": 5, "total": 7}
    assert names(second) == ["echo", "foxtrot"]
    assert second.json()["meta"] == {"page": 2, "page_size": 5, "total": 7}
    beyond = await world.get("s", world.base("asset"), {"list_page": "asset_list", "page": 9})
    assert beyond.json()["data"] == [] and beyond.json()["meta"]["total"] == 7
    sized = await world.get("s", world.base("asset"), {"list_page": "asset_list", "page_size": 2})
    assert sized.json()["meta"] == {"page": 1, "page_size": 2, "total": 7}


async def test_filters_with_list_page(world: CrudWorld) -> None:
    await seed_assets(world)
    base = {"list_page": "asset_list", "page_size": 100}

    equal = await world.get("s", world.base("asset"), {**base, "filter[quantity]": "2"})
    assert names(equal) == ["bravo"]
    many = await world.get(
        "s",
        world.base("asset"),
        [*base.items(), ("filter[quantity]", "2"), ("filter[quantity]", "4")],
    )
    assert names(many) == ["bravo", "delta"]
    ranged = await world.get(
        "s",
        world.base("asset"),
        {**base, "filter[quantity][gte]": "3", "filter[quantity][lte]": "5"},
    )
    assert names(ranged) == ["charlie", "delta", "echo"]
    decimal = await world.get("s", world.base("asset"), {**base, "filter[price][gte]": "30.25"})
    assert set(names(decimal)) == {"charlie", "delta", "echo", "foxtrot", "100%_off"}


async def test_sort_ascending_and_descending(world: CrudWorld) -> None:
    await seed_assets(world)
    base = {"list_page": "asset_list", "page_size": 100}

    desc = await world.get("s", world.base("asset"), {**base, "sort": "-quantity"})
    assert names(desc)[:3] == ["100%_off", "foxtrot", "echo"]
    asc = await world.get("s", world.base("asset"), {**base, "sort": "quantity"})
    assert names(asc)[:3] == ["alpha", "bravo", "charlie"]
    # price 在 columns 裡，decimal 依數值排序（不是字串）
    price = await world.get("s", world.base("asset"), {**base, "sort": "-price"})
    assert names(price)[0] == "100%_off"


async def test_search_escapes_like_wildcards(world: CrudWorld) -> None:
    await seed_assets(world)
    base = {"list_page": "asset_list", "page_size": 100}

    assert names(await world.get("s", world.base("asset"), {**base, "q": "ALPH"})) == ["alpha"]
    # 搜尋 serial（search_fields 有 serial）
    assert names(await world.get("s", world.base("asset"), {**base, "q": "SN-3"})) == ["charlie"]
    # % 與 _ 當一般字元，不是萬用字元
    assert names(await world.get("s", world.base("asset"), {**base, "q": "%"})) == ["100%_off"]
    assert names(await world.get("s", world.base("asset"), {**base, "q": "_"})) == ["100%_off"]
    assert names(await world.get("s", world.base("asset"), {**base, "q": "%_o"})) == ["100%_off"]
    # 空白字串視為沒帶
    assert len(names(await world.get("s", world.base("asset"), {**base, "q": "   "}))) == 7


async def test_list_without_list_page_uses_all_fields_and_title_search(world: CrudWorld) -> None:
    await seed_assets(world)

    # 沒有 list_page：只搜 title_field（name），搜不到 serial
    assert names(await world.get("s", world.base("asset"), {"q": "SN-3"})) == []
    assert names(await world.get("s", world.base("asset"), {"q": "charl"})) == ["charlie"]
    contains = await world.get(
        "s", world.base("asset"), {"filter[name][contains]": "a", "sort": "name"}
    )
    assert names(contains) == ["alpha", "bravo", "charlie", "delta"]
    # 沒有 list_page：預設 created_at desc、每頁 20
    default = await world.get("s", world.base("asset"))
    assert default.json()["meta"] == {"page": 1, "page_size": 20, "total": 7}
    assert names(default)[0] == "100%_off"  # 最後建立的在最前面
    # 系統欄位也能篩選、排序
    by_creator = await world.get(
        "s",
        world.base("asset"),
        {"filter[created_by]": str(world.users["s"].id), "sort": "-updated_at"},
    )
    assert len(names(by_creator)) == 7


async def test_reserved_word_field_is_quoted(world: CrudWorld) -> None:
    for number in (3, 1, 7):
        await world.create("a1", valid_work_request(title=f"順序 {number}", order=number))

    ordered = await world.get("a1", world.base(), {"sort": "order"})
    assert [r["values"]["order"] for r in ordered.json()["data"]] == [1, 3, 7]
    ranged = await world.get("a1", world.base(), {"filter[order][gte]": "3", "sort": "-order"})
    assert [r["values"]["order"] for r in ranged.json()["data"]] == [7, 3]
    equal = await world.get("a1", world.base(), {"filter[order]": "1"})
    assert [r["values"]["order"] for r in equal.json()["data"]] == [1]


async def test_work_request_list_page_filters(world: CrudWorld) -> None:
    await world.create("a1", valid_work_request(title="報表", category="report"))
    await world.create("a1", valid_work_request(title="硬體", category="hardware"))
    base = {"list_page": "request_list"}

    report = await world.get("a1", world.base(), {**base, "filter[category]": "report"})
    assert [r["values"]["title"] for r in report.json()["data"]] == ["報表"]
    by_state = await world.get("a1", world.base(), {**base, "filter[state]": "draft"})
    assert len(by_state.json()["data"]) == 2
    by_department = await world.get(
        "a1", world.base(), {**base, "filter[created_department_id]": str(world.child)}
    )
    assert by_department.json()["data"] == []
    # request_list 的 search_fields 是 title、description
    by_text = await world.get("a1", world.base(), {**base, "q": "月報表"})
    assert len(by_text.json()["data"]) == 2


@pytest.mark.parametrize(
    ("params", "field", "code"),
    [
        ({"filter[title;DROP TABLE x]": "1"}, "filter[title;DROP TABLE x]", "unknown_field"),
        ({'filter["title"]': "1"}, 'filter["title"]', "unknown_field"),
        ({"filter[title--]": "1"}, "filter[title--]", "unknown_field"),
        ({"filter[../etc/passwd]": "1"}, "filter[../etc/passwd]", "unknown_field"),
        ({"filter[a][b][c]": "1"}, "filter[a][b][c]", "unknown_field"),
        ({"filter[]": "1"}, "filter[]", "unknown_field"),
        ({"filter[title": "1"}, "filter[title", "unknown_field"),
        ({"filter[deleted_at]": "2020-01-01"}, "filter[deleted_at]", "unknown_field"),
        ({"filter[id]": str(uuid.uuid4())}, "filter[id]", "unknown_field"),
        ({"filter[title][gte]": "a"}, "filter[title][gte]", "invalid_operator"),
        ({"filter[progress][contains]": "1"}, "filter[progress][contains]", "invalid_operator"),
        ({"filter[title][regex]": "."}, "filter[title][regex]", "invalid_operator"),
        ({"filter[title][]": "a"}, "filter[title][]", "invalid_operator"),
        ({"filter[progress]": "abc"}, "filter[progress]", "invalid_value"),
        ({"filter[progress]": "1.5"}, "filter[progress]", "invalid_value"),
        ({"filter[progress]": "9" * 40}, "filter[progress]", "invalid_value"),
        ({"filter[estimated_hours][gte]": "NaN"}, "filter[estimated_hours][gte]", "invalid_value"),
        ({"filter[category]": "no_such_option"}, "filter[category]", "invalid_value"),
        ({"filter[state]": "no_such_state"}, "filter[state]", "invalid_value"),
        ({"filter[assignee]": "not-a-uuid"}, "filter[assignee]", "invalid_value"),
        ({"filter[expected_date]": "2027-13-45"}, "filter[expected_date]", "invalid_value"),
        ({"filter[expected_date]": "20270101"}, "filter[expected_date]", "invalid_value"),
        (
            {"filter[closed_at][gte]": "2027-01-01T00:00:00"},
            "filter[closed_at][gte]",
            "invalid_value",
        ),
        ({"filter[title]": "a\x00b"}, "filter[title]", "invalid_value"),
        ({"filter[title][contains]": "x", "sort": "title;DROP"}, "sort", "unknown_field"),
        ({"sort": '"title"'}, "sort", "unknown_field"),
        ({"sort": "title--"}, "sort", "unknown_field"),
        ({"sort": "../"}, "sort", "unknown_field"),
        ({"sort": "-"}, "sort", "unknown_field"),
        ({"sort": "deleted_at"}, "sort", "unknown_field"),
        ({"sort": "id"}, "sort", "unknown_field"),
        ({"q": "x" * 201}, "q", "invalid_value"),
        ({"q": "a\x00b"}, "q", "invalid_value"),
        ({"page": "0"}, "page", "invalid_value"),
        ({"page": "abc"}, "page", "invalid_value"),
        ({"page": "99999999999999999999"}, "page", "invalid_value"),
        ({"page_size": "0"}, "page_size", "invalid_value"),
        ({"page_size": "101"}, "page_size", "invalid_value"),
        ({"list_page": "nope"}, "list_page", "invalid_value"),
        ({"list_page": "request_form"}, "list_page", "invalid_value"),
        ({"list_page": "asset_list"}, "list_page", "invalid_value"),  # 別的實體的 list 頁
        ({"list_page": "request_detail"}, "list_page", "invalid_value"),
    ],
)
async def test_invalid_list_parameters_are_422(
    world: CrudWorld, params: dict[str, str], field: str, code: str
) -> None:
    await world.create("a1")

    response = await world.get("a1", world.base(), params)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert (field[:100], code) in [
        (d["field"], d["code"]) for d in response.json()["error"]["details"]
    ]
    # 沒有造成任何副作用，資料還在
    assert len((await world.get("a1", world.base())).json()["data"]) == 1


async def test_overlong_filter_key_is_422_with_truncated_field(world: CrudWorld) -> None:
    key = "filter[" + "x" * 500 + "]"

    response = await world.get("a1", world.base(), {key: "1"})

    assert response.status_code == 422
    [detail] = response.json()["error"]["details"]
    assert detail["code"] == "unknown_field" and len(detail["field"]) == 100


async def test_whitelist_differs_with_list_page(world: CrudWorld) -> None:
    """list_page 的白名單只有 page.filters／page.columns；沒有 list_page 才是全部欄位。"""
    await world.create("a1")

    # request_list 的 filters 沒有 title、columns 沒有 description
    with_page = await world.get(
        "a1", world.base(), {"list_page": "request_list", "filter[title]": "x"}
    )
    assert with_page.status_code == 422
    without_page = await world.get("a1", world.base(), {"filter[title]": "x"})
    assert without_page.status_code == 200
    sort_page = await world.get(
        "a1", world.base(), {"list_page": "request_list", "sort": "description"}
    )
    assert sort_page.status_code == 422
    assert (await world.get("a1", world.base(), {"sort": "description"})).status_code == 200
    # 沒有 search_fields 的 list 頁帶 q → 422、沒有 title_field 的實體帶 q → 422：由單元測試涵蓋
    unknown = await world.get("a1", world.base(), {"unknown_param": "x", "env_extra": "1"})
    assert unknown.status_code == 200  # 未知的查詢參數一律忽略


async def test_list_only_returns_declared_values_and_no_deleted(world: CrudWorld) -> None:
    keep = await world.create("a1", valid_work_request(title="保留"))
    drop = await world.create("a1", valid_work_request(title="刪掉"))
    await world.delete("a1", f"{world.base()}/{drop}")

    response = await world.get("a1", world.base())

    [record] = response.json()["data"]
    assert record["id"] == keep
    declared = {
        "title", "category", "priority", "description", "expected_date", "estimated_hours",
        "assignee", "progress", "actual_hours", "test_notes", "closed_at", "ticket_no",
        "requester_dept", "asset", "order",
    }  # fmt: skip
    system = {"state", "created_by", "created_department_id", "created_at", "updated_at"}
    assert set(record["values"]) == declared | system
    assert set(record["display"]) == {
        "assignee",
        "requester_dept",
        "asset",
        "created_by",
        "created_department_id",
    }
