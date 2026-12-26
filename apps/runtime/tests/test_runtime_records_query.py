"""列表查詢參數（#83）：白名單、注入字串、運算子與型別、值的解析、編譯後的 SQL、分頁界限。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from records_dsl import compile_pg, entity_table, unit_dsl

from jb_one_runtime.errors import RuntimeAppError
from jb_one_runtime.records.query import ListQuery, parse_list_query
from jb_one_runtime.records.tables import EntityTable

DSL = unit_dsl()
ITEM = entity_table("item")
PLAIN = entity_table("plain")
ROLES = frozenset({"applicant"})


def parse(
    params: list[tuple[str, str]] | dict[str, str],
    et: EntityTable = ITEM,
    roles: frozenset[str] = ROLES,
) -> ListQuery:
    items = list(params.items()) if isinstance(params, dict) else params
    return parse_list_query(items, DSL, et, roles)


def rejects(
    params: list[tuple[str, str]] | dict[str, str],
    et: EntityTable = ITEM,
    roles: frozenset[str] = ROLES,
) -> list[tuple[str, str]]:
    with pytest.raises(RuntimeAppError) as caught:
        parse(params, et, roles)
    error = caught.value
    assert error.status_code == 422 and error.code == "VALIDATION_ERROR"
    return [(d["field"], d["code"]) for d in error.details]


def compiled(lq: ListQuery) -> tuple[str, dict[str, Any]]:
    stmt = sa.select(ITEM.table.c.id).where(*lq.conditions).order_by(*lq.order_by)
    result = compile_pg(stmt)
    # 去掉 schema 前綴，斷言比較好讀（前綴另有測試）
    return str(result).replace("app_demo_test.", ""), dict(result.params)


# ---- 白名單 ----


def test_list_page_whitelist_for_filters() -> None:
    assert parse({"list_page": "item_list", "filter[kind]": "a"}).conditions
    # price、due 在 filters 裡；name 不在
    assert rejects({"list_page": "item_list", "filter[name]": "x"}) == [
        ("filter[name]", "unknown_field")
    ]
    # 沒有 list_page：所有自訂欄位與系統欄位
    assert parse({"filter[name]": "x"}).conditions
    assert parse({"filter[created_at][gte]": "2026-01-01T00:00:00Z"}).conditions


def test_whitelist_for_sort() -> None:
    # 有 list_page：columns ∪ {default_sort.field}（name 同時是 default_sort）
    assert parse({"list_page": "item_list", "sort": "qty"}).order_by
    assert parse({"list_page": "item_list", "sort": "-created_at"}).order_by
    assert rejects({"list_page": "item_list", "sort": "note"}) == [("sort", "unknown_field")]
    assert parse({"sort": "note"}).order_by  # 沒有 list_page：全部欄位
    assert parse({"sort": "-updated_at"}).order_by
    for hidden in ("id", "deleted_at", "-id", "nothing"):
        assert rejects({"sort": hidden}) == [("sort", "unknown_field")]


def test_default_sort_and_page_size() -> None:
    with_page = parse({"list_page": "item_list"})
    assert with_page.page_size == 10
    sql, _ = compiled(with_page)
    assert sql.endswith("ORDER BY item.name ASC, item.id ASC")
    without_page = parse({})
    assert without_page.page_size == 20
    assert compiled(without_page)[0].endswith("ORDER BY item.created_at DESC, item.id ASC")
    # page 沒有 default_sort、page_size：created_at desc、20
    plain_default = parse({"list_page": "item_list_staff"}, roles=frozenset({"it_staff"}))
    assert plain_default.page_size == 20
    assert compiled(plain_default)[0].endswith("ORDER BY item.created_at DESC, item.id ASC")


def test_sort_always_adds_id_as_second_key() -> None:
    sql, _ = compiled(parse({"sort": "-qty"}))
    assert sql.endswith("ORDER BY item.qty DESC, item.id ASC")


def test_search_whitelist() -> None:
    # 有 list_page：search_fields（name、code）
    sql, params = compiled(parse({"list_page": "item_list", "q": "abc"}))
    assert "item.name ILIKE" in sql and "item.code ILIKE" in sql and " OR " in sql
    assert set(params.values()) == {"%abc%"}
    # 沒有 list_page：只搜 title_field（name）
    sql, _ = compiled(parse({"q": "abc"}))
    assert "item.name ILIKE" in sql and "item.code" not in sql
    # list 頁的 search_fields 是空的又帶了 q → 422
    assert rejects({"list_page": "item_list_staff", "q": "x"}, roles=frozenset({"it_staff"})) == [
        ("q", "invalid_value")
    ]
    # 實體沒有 title_field 又帶了 q → 422
    assert rejects({"q": "x"}, et=PLAIN) == [("q", "invalid_value")]
    assert not parse({"q": "  "}, et=PLAIN).conditions  # 空字串視為沒帶


def test_list_page_must_be_visible_and_belong_to_the_entity() -> None:
    expected = [("list_page", "invalid_value")]
    assert rejects({"list_page": "nope"}) == expected
    assert rejects({"list_page": "item_form"}) == expected  # 不是 list 頁
    assert rejects({"list_page": "plain_list"}) == expected  # 別的實體
    assert rejects({"list_page": "item_list_staff"}) == expected  # applicant 看不到
    assert parse({"list_page": "item_list_staff"}, roles=frozenset({"it_staff"})).list_page
    assert parse({"list_page": "plain_list"}, et=PLAIN).list_page == "plain_list"


def test_state_filter_is_not_available_without_an_approval() -> None:
    assert rejects({"filter[state]": "draft"}, et=PLAIN) == [("filter[state]", "unknown_field")]
    assert rejects({"sort": "state"}, et=PLAIN) == [("sort", "unknown_field")]


# ---- 注入與不合法的 key ----


@pytest.mark.parametrize(
    "key",
    [
        "filter[title;DROP TABLE x]",
        'filter["name"]',
        "filter[name--]",
        "filter[../etc/passwd]",
        "filter[a][b][c]",
        "filter[name]]",
        "filter[[name]]",
        "filter[]",
        "filter[name",
        "filter[name'];--]",
        "filter[ name]",
        "filter[NAME]",
        "filter[" + "x" * 500 + "]",
    ],
)
def test_injection_in_filter_keys_is_422(key: str) -> None:
    result = rejects([(key, "1")])

    assert result == [(key[:100], "unknown_field")]


@pytest.mark.parametrize(
    "sort",
    ["title;DROP TABLE x", '"name"', "name--", "../", "name,id", "-", "--name", " name", "x" * 600],
)
def test_injection_in_sort_is_422(sort: str) -> None:
    assert rejects({"sort": sort}) == [("sort", "unknown_field")]


def test_unknown_query_parameters_are_ignored() -> None:
    lq = parse({"env": "test", "whatever": "1", "filterx": "2", "filter": "3", "unknown[a]": "4"})

    assert lq.conditions == [] and lq.page == 1


def test_repeated_single_value_parameters_are_422() -> None:
    assert rejects([("sort", "name"), ("sort", "-name")]) == [("sort", "invalid_value")]
    assert rejects([("q", "a"), ("q", "b")]) == [("q", "invalid_value")]
    assert rejects([("page", "1"), ("page", "2")]) == [("page", "invalid_value")]


def test_all_errors_are_collected() -> None:
    result = rejects({"sort": "zzz", "page": "0", "filter[nope]": "1", "q": "x" * 201})

    assert sorted(result) == sorted(
        [
            ("sort", "unknown_field"),
            ("page", "invalid_value"),
            ("filter[nope]", "unknown_field"),
            ("q", "invalid_value"),
        ]
    )


# ---- 運算子與型別 ----


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("filter[name][gte]", "a"),  # string 不能範圍
        ("filter[kind][gte]", "a"),
        ("filter[ok][lte]", "true"),
        ("filter[owner][gte]", str(uuid.uuid4())),
        ("filter[state][gte]", "draft"),
        ("filter[qty][contains]", "1"),  # 數字不能 contains
        ("filter[due][contains]", "2026"),
        ("filter[kind][contains]", "a"),
        ("filter[name][eq]", "a"),
        ("filter[name][regex]", "."),
        ("filter[name][]", "a"),
        ("filter[name][GTE]", "a"),
    ],
)
def test_operators_are_limited_by_type(key: str, value: str) -> None:
    assert rejects([(key, value)]) == [(key, "invalid_operator")]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("filter[qty][gte]", "1"),
        ("filter[qty][lte]", "9"),
        ("filter[price][gte]", "1.5"),
        ("filter[due][gte]", "2026-12-26"),
        ("filter[at][lte]", "2026-12-26T00:00:00Z"),
        ("filter[created_at][gte]", "2026-12-26T00:00:00+08:00"),
        ("filter[name][contains]", "abc"),
        ("filter[note][contains]", "abc"),
    ],
)
def test_valid_operators(key: str, value: str) -> None:
    assert len(parse([(key, value)]).conditions) == 1


def test_equal_and_in() -> None:
    single = compiled(parse({"filter[kind]": "a"}))
    assert "item.kind = %(kind_1)s" in single[0] and single[1]["kind_1"] == "a"
    many = compiled(parse([("filter[kind]", "a"), ("filter[kind]", "b")]))
    assert "item.kind IN (" in many[0]
    assert sorted(many[1]["kind_1"]) == ["a", "b"]


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("filter[qty]", "5", 5),
        ("filter[qty]", "-5", -5),
        ("filter[price][gte]", "12.50", Decimal("12.50")),
        ("filter[due][gte]", "2026-12-26", date(2026, 12, 26)),
        ("filter[at][gte]", "2026-12-26T08:00:00+08:00", datetime(2026, 12, 26, 0, 0, tzinfo=UTC)),
        ("filter[at][gte]", "2026-12-26T08:00:00Z", datetime(2026, 12, 26, 8, 0, tzinfo=UTC)),
        ("filter[kind]", "b", "b"),
        ("filter[state]", "done", "done"),
        (
            "filter[owner]",
            "11111111-1111-1111-1111-111111111111",
            uuid.UUID(int=0x11111111111111111111111111111111),
        ),
    ],
)
def test_values_are_parsed_to_python_types(key: str, value: str, expected: Any) -> None:
    _, params = compiled(parse({key: value}))

    assert expected in params.values()
    assert any(type(v) is type(expected) for v in params.values())


def test_boolean_values() -> None:
    assert "item.ok = true" in compiled(parse({"filter[ok]": "true"}))[0]
    assert "item.ok = false" in compiled(parse({"filter[ok]": "false"}))[0]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("filter[qty]", "abc"),
        ("filter[qty]", "1.5"),
        ("filter[qty]", ""),
        ("filter[qty]", "9" * 30),
        ("filter[qty]", "１２"),  # 全形數字
        ("filter[price][gte]", "NaN"),
        ("filter[price][gte]", "1e3"),
        ("filter[price][gte]", "9" * 30),
        ("filter[ok]", "yes"),
        ("filter[ok]", "TRUE"),
        ("filter[ok]", "1"),
        ("filter[kind]", "c"),
        ("filter[state]", "unknown"),
        ("filter[owner]", "not-a-uuid"),
        ("filter[due][gte]", "2026-02-30"),
        ("filter[due][gte]", "20261226"),
        ("filter[due][gte]", "2026-W01-1"),
        ("filter[at][gte]", "2026-12-26T00:00:00"),  # 沒有時區
        ("filter[at][gte]", "2026-12-26"),
        ("filter[at][gte]", "yesterday"),
        ("filter[name]", "a\x00b"),
        ("filter[name]", "x" * 1001),
    ],
)
def test_invalid_values_are_422(key: str, value: str) -> None:
    assert rejects([(key, value)]) == [(key, "invalid_value")]


def test_too_many_values_and_repeated_range_values() -> None:
    assert rejects([("filter[kind]", "a")] * 101) == [("filter[kind]", "invalid_value")]
    assert rejects([("filter[qty][gte]", "1"), ("filter[qty][gte]", "2")]) == [
        ("filter[qty][gte]", "invalid_value")
    ]


# ---- 編譯後的 SQL ----


def test_compiled_sql_has_no_user_strings_and_binds_values() -> None:
    evil = "x'; DROP TABLE item; --"
    lq = parse(
        [
            ("list_page", "item_list"),
            ("q", evil),
            ("filter[kind]", "a"),
            ("filter[qty][gte]", "3"),
            ("sort", "-qty"),
        ]
    )

    sql, params = compiled(lq)

    assert evil not in sql and "DROP" not in sql
    assert f"%{evil}%" in params.values()
    assert "3" not in sql.split("ORDER BY")[0].replace("%(", "")  # 數字也是參數
    assert 3 in params.values() and "a" in params.values()


def test_like_wildcards_are_escaped() -> None:
    lq = parse({"q": "50%_off\\x", "filter[name][contains]": "a%b_c"})

    sql, params = compiled(lq)

    assert "ESCAPE '\\'" in sql
    assert "%50\\%\\_off\\\\x%" in params.values()
    assert "%a\\%b\\_c%" in params.values()


def test_reserved_word_column_is_quoted() -> None:
    lq = parse({"filter[order][gte]": "1", "sort": "order"})

    sql, _ = compiled(lq)

    assert 'item."order" >=' in sql and 'ORDER BY item."order" ASC' in sql


def test_qualified_table_name_uses_the_app_schema() -> None:
    assert ITEM.schema == "app_demo_test"
    sql = str(compile_pg(sa.select(ITEM.table.c.id)))
    assert "FROM app_demo_test.item" in sql


# ---- 分頁 ----


@pytest.mark.parametrize(
    ("params", "page", "size"),
    [
        ({}, 1, 20),
        ({"page": "1", "page_size": "1"}, 1, 1),
        ({"page": "3", "page_size": "100"}, 3, 100),
        ({"page": "1000000"}, 1_000_000, 20),
    ],
)
def test_page_bounds_accept(params: dict[str, str], page: int, size: int) -> None:
    lq = parse(params)

    assert (lq.page, lq.page_size) == (page, size)
    assert lq.offset == (page - 1) * size


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"page": "0"}, "page"),
        ({"page": "-1"}, "page"),
        ({"page": "1000001"}, "page"),
        ({"page": "1.5"}, "page"),
        ({"page": ""}, "page"),
        ({"page": "99999999999999999999"}, "page"),
        ({"page_size": "0"}, "page_size"),
        ({"page_size": "101"}, "page_size"),
        ({"page_size": "abc"}, "page_size"),
    ],
)
def test_page_bounds_reject(params: dict[str, str], field: str) -> None:
    assert rejects(params) == [(field, "invalid_value")]


def test_list_page_page_size_is_capped() -> None:
    dsl_page = DSL.pages[0]
    assert getattr(dsl_page, "page_size", None) == 10
    assert parse({"list_page": "item_list", "page_size": "100"}).page_size == 100
