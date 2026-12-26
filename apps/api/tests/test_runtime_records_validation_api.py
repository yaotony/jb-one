"""寫入驗證（#83）：逐類 422、`details[].field` 與 code、資料庫階段的檢查（unique、reference、
user、department），以及 PATCH 只驗證有帶的欄位。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from tests.application_helpers import disable_user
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


def errors_of(response: httpx.Response) -> list[tuple[str, str]]:
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["success"] is False and body["error"]["code"] == "VALIDATION_ERROR"
    assert all(d["message"] for d in body["error"]["details"])
    return [(d["field"], d["code"]) for d in body["error"]["details"]]


async def post_wr(world: CrudWorld, who: str = "a1", **fields: Any) -> httpx.Response:
    return await world.post(who, world.base(), valid_work_request(**fields))


async def count_records(world: CrudWorld, who: str = "s") -> int:
    return int((await world.get(who, world.base(), {"page_size": 1})).json()["meta"]["total"])


async def test_required_fields_are_collected_in_one_response(world: CrudWorld) -> None:
    response = await world.post("a1", world.base(), {})

    # priority 有預設值所以不缺；其他必填欄位逐欄列出
    assert errors_of(response) == [
        ("title", "required"),
        ("category", "required"),
        ("description", "required"),
        ("estimated_hours", "required"),
    ]


async def test_empty_string_counts_as_null_and_null_skips_default(world: CrudWorld) -> None:
    response = await post_wr(world, title="", priority=None)

    assert errors_of(response) == [("title", "required"), ("priority", "required")]
    ok = await post_wr(world, expected_date="", assignee="", asset="", order=None)
    assert ok.status_code == 201, ok.text
    values = ok.json()["data"]["values"]
    assert (
        values["expected_date"] is None and values["assignee"] is None and values["order"] is None
    )


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("progress", 101, "out_of_range"),
        ("progress", -1, "out_of_range"),
        ("order", 0, "out_of_range"),
        ("order", 11, "out_of_range"),
        ("progress", "5", "invalid_type"),
        ("progress", 5.5, "invalid_type"),
        ("progress", True, "invalid_type"),
        ("estimated_hours", 10000, "out_of_range"),
        ("estimated_hours", "-0.5", "out_of_range"),
        ("estimated_hours", "1.25", "scale"),
        ("estimated_hours", "abc", "invalid_type"),
        ("estimated_hours", "NaN", "invalid_type"),
        ("estimated_hours", "Infinity", "invalid_type"),
        ("estimated_hours", True, "invalid_type"),
        ("estimated_hours", "1e3", "invalid_type"),
        ("title", "字" * 201, "too_long"),
        ("title", 123, "invalid_type"),
        ("title", "含\x00字元", "invalid_type"),
        ("category", "no_such_option", "invalid_option"),
        ("category", 1, "invalid_type"),
        ("ticket_no", "XX-1", "pattern"),
        ("ticket_no", "WR-12345", "too_long"),  # 長度檢查先於 pattern
        ("expected_date", "2027-02-30", "invalid_type"),
        ("expected_date", "2027/01/10", "invalid_type"),
        ("expected_date", 20270110, "invalid_type"),
        ("closed_at", "2027-01-01T00:00:00", "invalid_type"),  # 沒有時區
        ("closed_at", "not a time", "invalid_type"),
        ("closed_at", 5, "invalid_type"),
        ("assignee", "not-a-uuid", "invalid_type"),
        ("assignee", 5, "invalid_type"),
        ("asset", "not-a-uuid", "invalid_type"),
        ("requester_dept", "not-a-uuid", "invalid_type"),
        ("unknown_field_x", 1, "unknown_field"),
        ("state", "draft", "not_allowed"),
        ("created_by", str(uuid.uuid4()), "not_allowed"),
        ("created_department_id", str(uuid.uuid4()), "not_allowed"),
        ("created_at", "2020-01-01T00:00:00Z", "not_allowed"),
        ("updated_at", "2020-01-01T00:00:00Z", "not_allowed"),
        ("deleted_at", None, "not_allowed"),
        ("id", str(uuid.uuid4()), "not_allowed"),
    ],
)
async def test_field_errors(world: CrudWorld, field: str, value: Any, code: str) -> None:
    response = await post_wr(world, **{field: value})

    assert errors_of(response) == [(field, code)]
    assert await count_records(world) == 0  # 沒有寫入


async def test_valid_boundary_values_are_accepted(world: CrudWorld) -> None:
    response = await post_wr(
        world,
        progress=100,
        order=10,
        estimated_hours=9999,
        title="字" * 200,
        ticket_no="WR-0001",
        closed_at="2027-01-01T08:00:00+08:00",
        expected_date="2027-01-10",
    )

    assert response.status_code == 201, response.text
    values = response.json()["data"]["values"]
    assert values["estimated_hours"] == "9999.0" and values["progress"] == 100
    assert values["closed_at"] == "2027-01-01T00:00:00+00:00"  # 輸出一律是 UTC


async def test_decimal_accepts_numbers_and_strings(world: CrudWorld) -> None:
    for raw, expected in ((12.5, "12.5"), (3, "3.0"), ("7", "7.0"), ("0.5", "0.5")):
        response = await post_wr(world, estimated_hours=raw)
        assert response.status_code == 201, (raw, response.text)
        assert response.json()["data"]["values"]["estimated_hours"] == expected


async def test_decimal_integer_part_is_limited_to_the_column(world: CrudWorld) -> None:
    # asset.price 沒有 max：整數部分超過 18 位是 out_of_range，18 位可以
    too_big = await world.post("a1", world.base("asset"), {"name": "a", "price": "1" + "0" * 18})
    assert errors_of(too_big) == [("price", "out_of_range")]
    fine = await world.post("a1", world.base("asset"), {"name": "b", "price": "9" * 18 + ".99"})
    assert fine.status_code == 201, fine.text
    assert fine.json()["data"]["values"]["price"] == "9" * 18 + ".99"
    too_precise = await world.post("a1", world.base("asset"), {"name": "c", "price": "1.001"})
    assert errors_of(too_precise) == [("price", "scale")]


async def test_multiple_errors_are_merged_in_one_422(world: CrudWorld) -> None:
    response = await world.post(
        "a1",
        world.base(),
        valid_work_request(
            title="", progress=500, category="zzz", assignee=str(uuid.uuid4()), unknown_x=1
        ),
    )

    assert sorted(errors_of(response)) == sorted(
        [
            ("title", "required"),
            ("progress", "out_of_range"),
            ("category", "invalid_option"),
            ("assignee", "user_inactive"),
            ("unknown_x", "unknown_field"),
        ]
    )


# ---- 資料庫階段 ----


async def test_unique_and_soft_delete(world: CrudWorld) -> None:
    first = await world.create("a1", valid_work_request(ticket_no="WR-0001"))

    duplicate = await post_wr(world, "a2", ticket_no="WR-0001")
    assert errors_of(duplicate) == [("ticket_no", "unique")]
    assert await count_records(world) == 1

    # 軟刪除之後，同值可以再建
    assert (await world.delete("a1", f"{world.base()}/{first}")).status_code == 200
    again = await post_wr(world, "a2", ticket_no="WR-0001")
    assert again.status_code == 201, again.text


async def test_concurrent_duplicates_are_422_not_500(world: CrudWorld) -> None:
    """並行寫入時應用層的檢查看不到對方尚未提交的資料，資料庫的唯一索引擋下 → 422 `unique`。"""
    responses = await asyncio.gather(
        *(post_wr(world, ticket_no="WR-7777") for _ in range(6)),
        *(world.post("a1", world.base("asset"), {"name": "同名"}) for _ in range(6)),
    )

    work_requests, assets = responses[:6], responses[6:]
    for group, field in ((work_requests, "ticket_no"), (assets, "name")):
        assert sorted(r.status_code for r in group) == [201, 422, 422, 422, 422, 422]
        for failed in (r for r in group if r.status_code == 422):
            assert errors_of(failed) == [(field, "unique")]  # 從索引名稱對回欄位，不是 `_record`


async def test_unique_on_patch_excludes_self(world: CrudWorld) -> None:
    mine = await world.create("a1", valid_work_request(ticket_no="WR-0001"))
    other = await world.create("a1", valid_work_request(ticket_no="WR-0002"))

    same_value = await world.patch("a1", f"{world.base()}/{mine}", {"ticket_no": "WR-0001"})
    assert same_value.status_code == 200
    clash = await world.patch("a1", f"{world.base()}/{other}", {"ticket_no": "WR-0001"})
    assert errors_of(clash) == [("ticket_no", "unique")]
    free = await world.patch("a1", f"{world.base()}/{other}", {"ticket_no": "WR-0003"})
    assert free.status_code == 200


async def test_unique_null_values_do_not_conflict(world: CrudWorld) -> None:
    for _ in range(2):
        assert (await post_wr(world)).status_code == 201  # ticket_no 都是 null


async def test_unique_applies_across_scopes_with_a_single_message(world: CrudWorld) -> None:
    """唯一性是整個應用範圍；a3 看不到 a1 的資產，但同名一樣不行。"""
    await world.create_asset("a1", "共用名稱")

    response = await world.post("a3", world.base("asset"), {"name": "共用名稱"})

    assert errors_of(response) == [("name", "unique")]


async def test_composite_unique_lists_every_field(world: CrudWorld) -> None:
    await world.create_asset("a1", "甲", serial="SN-1", quantity=2)

    clash = await world.post(
        "a1", world.base("asset"), {"name": "乙", "serial": "SN-1", "quantity": 2}
    )
    assert errors_of(clash) == [("serial", "unique"), ("quantity", "unique")]
    # 組合中有 null 就不檢查
    no_quantity = await world.post("a1", world.base("asset"), {"name": "丙", "serial": "SN-1"})
    assert no_quantity.status_code == 201
    different = await world.post(
        "a1", world.base("asset"), {"name": "丁", "serial": "SN-1", "quantity": 3}
    )
    assert different.status_code == 201


async def test_reference_not_found_cases(world: CrudWorld) -> None:
    others = await world.create_asset("a3", "別人的")
    mine = await world.create_asset("a1", "我的")
    removed = await world.create_asset("a1", "已刪除")
    assert (await world.delete("s", f"{world.base('asset')}/{removed}")).status_code == 200

    for target in (str(uuid.uuid4()), others, removed):
        response = await post_wr(world, asset=target)
        assert errors_of(response) == [("asset", "reference_not_found")], target
    assert (await post_wr(world, asset=mine)).status_code == 201
    # it_staff 對 asset 是 all：別人的也能參照
    assert (await post_wr(world, "s", asset=others)).status_code == 201


async def test_reference_requires_read_permission_on_target(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    def hide_assets(dsl: dict[str, Any]) -> None:
        dsl["permissions"] = [
            p
            for p in dsl["permissions"]
            if not (p["entity"] == "asset" and p["role"] == "applicant")
        ]

    async with crud_world(runtime_db, redis_url, make_auth_client, dsl_transform=hide_assets) as w:
        asset = await w.create_asset("s", "資產")
        denied = await post_wr(w, "a1", asset=asset)
        assert errors_of(denied) == [("asset", "reference_not_found")]
        assert (await post_wr(w, "s", asset=asset)).status_code == 201


async def test_user_must_exist_and_be_active(world: CrudWorld) -> None:
    disabled = world.users["a2"]
    await disable_user(world.db.database_url, disabled.id)

    for target in (str(disabled.id), str(uuid.uuid4())):
        response = await post_wr(world, assignee=target)
        assert errors_of(response) == [("assignee", "user_inactive")]
        # 訊息一律相同，不透露是不存在還是停用
        assert response.json()["error"]["details"][0]["message"] == "找不到這位使用者，或已停用"
    assert (await post_wr(world, assignee=str(world.users["a3"].id))).status_code == 201


async def test_department_must_exist(world: CrudWorld) -> None:
    missing = await post_wr(world, requester_dept=str(uuid.uuid4()))
    assert errors_of(missing) == [("requester_dept", "department_not_found")]
    ok = await post_wr(world, requester_dept=str(world.child))
    assert ok.status_code == 201
    assert ok.json()["data"]["values"]["requester_dept"] == str(world.child)
    assert ok.json()["data"]["display"]["requester_dept"] is not None


async def test_update_validates_only_given_fields(world: CrudWorld) -> None:
    record_id = await world.create("a1")
    # 模擬 DSL 改版、被保留下來的舊資料：progress 超過現在的上限
    await world.sql(
        "UPDATE <s>work_request SET progress = 500, ticket_no = 'bad' WHERE id = $1",
        uuid.UUID(record_id),
    )

    ok = await world.patch("a1", f"{world.base()}/{record_id}", {"title": "仍然可以改別的欄位"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["values"]["progress"] == 500
    # 有帶的欄位才驗證：舊的不合法值只要不重送，就不會擋住其他欄位的修改
    resent = await world.patch("a1", f"{world.base()}/{record_id}", {"progress": 500})
    assert errors_of(resent) == [("progress", "out_of_range")]


async def test_update_required_field_cannot_be_nulled(world: CrudWorld) -> None:
    record_id = await world.create("a1")

    response = await world.patch(
        "a1", f"{world.base()}/{record_id}", {"title": None, "category": ""}
    )

    assert errors_of(response) == [("title", "required"), ("category", "required")]


async def test_update_unchanged_reference_is_not_rechecked(world: CrudWorld) -> None:
    asset = await world.create_asset("a1", "原資產")
    record_id = await world.create("a1", valid_work_request(asset=asset))
    await world.sql(
        "UPDATE <s>asset SET created_by = $1 WHERE id = $2", world.users["a3"].id, uuid.UUID(asset)
    )
    foreign = await world.create_asset("a3", "別人的新資產")

    keep = await world.patch("a1", f"{world.base()}/{record_id}", {"asset": asset, "title": "x"})
    assert keep.status_code == 200, keep.text
    change = await world.patch("a1", f"{world.base()}/{record_id}", {"asset": foreign})
    assert errors_of(change) == [("asset", "reference_not_found")]


async def test_update_errors_and_database_phase_merge(world: CrudWorld) -> None:
    record_id = await world.create("a1", valid_work_request(ticket_no="WR-0001"))
    await world.create("a1", valid_work_request(ticket_no="WR-0002"))

    response = await world.patch(
        "a1",
        f"{world.base()}/{record_id}",
        {"ticket_no": "WR-0002", "progress": 999, "assignee": str(uuid.uuid4())},
    )

    assert sorted(errors_of(response)) == sorted(
        [("ticket_no", "unique"), ("progress", "out_of_range"), ("assignee", "user_inactive")]
    )
