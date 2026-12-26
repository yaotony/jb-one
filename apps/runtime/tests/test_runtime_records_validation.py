"""寫入驗證（#83）：純函式階段，1.5 表中每個錯誤碼至少一正一反。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from records_dsl import unit_dsl, unit_dsl_json

from jb_one_runtime.errors import RuntimeAppError
from jb_one_runtime.records.validation import (
    APP_TIMEZONE,
    DefaultContext,
    FieldError,
    default_context,
    unique_groups,
    validate_create,
    validate_update,
)

DSL = unit_dsl()
ITEM = DSL.entities[0]
USER = uuid.UUID(int=7)
DEPARTMENT = uuid.UUID(int=8)
NOW = datetime(2026, 12, 26, 20, 0, tzinfo=UTC)  # 台北時間已經是 12/27 04:00
CTX = DefaultContext(USER, DEPARTMENT, NOW, NOW.astimezone(APP_TIMEZONE).date())


def create(**fields: Any) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    values, errors = validate_create(ITEM, {"name": "甲", **fields}, CTX)
    return values, [(e.field, e.code) for e in errors]


def update(**fields: Any) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    values, errors = validate_update(ITEM, fields)
    return values, [(e.field, e.code) for e in errors]


def only_error(field: str, value: Any) -> list[tuple[str, str]]:
    return create(**{field: value})[1]


# ---- body ----


@pytest.mark.parametrize("body", [[], "x", 1, None, [{"name": "a"}]])
def test_body_must_be_an_object(body: Any) -> None:
    for create_mode in (True, False):
        with pytest.raises(RuntimeAppError) as caught:
            if create_mode:
                validate_create(ITEM, body, CTX)
            else:
                validate_update(ITEM, body)
        assert caught.value.status_code == 422
        assert caught.value.details == [
            {"field": "_record", "code": "invalid_type", "message": "請求內容必須是 JSON 物件"}
        ]


# ---- unknown_field／not_allowed ----


def test_unknown_field() -> None:
    assert only_error("nothing", 1) == [("nothing", "unknown_field")]
    assert only_error("x" * 300, 1) == [("x" * 100, "unknown_field")]  # 欄位名稱截到 100 字


@pytest.mark.parametrize(
    "field",
    [
        "id",
        "state",
        "created_by",
        "created_department_id",
        "created_at",
        "updated_at",
        "deleted_at",
    ],
)
def test_system_fields_and_state_are_not_allowed(field: str) -> None:
    assert only_error(field, "x") == [(field, "not_allowed")]
    assert update(**{field: "x"})[1] == [(field, "not_allowed")]


# ---- required ----


def test_required() -> None:
    assert validate_create(ITEM, {}, CTX)[1] == [FieldError("name", "required", "這個欄位必填")]
    assert only_error("name", None) == [("name", "required")]
    assert only_error("name", "") == [("name", "required")]
    assert create(name="甲")[1] == []


def test_required_on_update_only_when_set_to_null() -> None:
    assert update(name=None)[1] == [("name", "required")]
    assert update(name="")[1] == [("name", "required")]
    assert update(note="xx") == ({"note": "xx"}, [])  # 沒帶必填欄位不算錯


def test_empty_string_is_null() -> None:
    values, errors = create(note="", qty="", due="", at="", owner="", kind="", ok="", price="")

    assert errors == []
    for code in ("note", "qty", "due", "at", "owner", "kind", "ok", "price"):
        assert values[code] is None
    assert update(note="")[0] == {"note": None}


def test_strings_are_not_trimmed() -> None:
    assert create(name="  甲  ")[0]["name"] == "  甲  "


# ---- invalid_type ----


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("qty", True),
        ("qty", 1.5),
        ("qty", 5.0),
        ("qty", "5"),
        ("qty", [1]),
        ("price", "abc"),
        ("price", "NaN"),
        ("price", "Infinity"),
        ("price", float("nan")),
        ("price", float("inf")),
        ("price", True),
        ("price", "1e2"),
        ("price", " 1"),
        ("price", "１２"),
        ("price", {"a": 1}),
        ("ok", "true"),
        ("ok", 1),
        ("due", "2027-02-30"),
        ("due", "2027/01/01"),
        ("due", "20270101"),
        ("due", 5),
        ("at", "2027-01-01T00:00:00"),  # D10：沒有時區
        ("at", "2027-01-01"),
        ("at", "garbage"),
        ("at", 5),
        ("owner", "not-a-uuid"),
        ("owner", 5),
        ("parent", "xyz"),
        ("dept", "xyz"),
        ("name", 5),
        ("note", ["a"]),
        ("name", "a\x00b"),
        ("kind", 5),
    ],
)
def test_invalid_type(field: str, value: Any) -> None:
    assert only_error(field, value) == [(field, "invalid_type")]


def test_valid_types() -> None:
    values, errors = create(
        qty=5,
        price="12.5",
        ok=False,
        due="2027-01-10",
        at="2027-01-10T08:00:00+08:00",
        owner=str(USER),
        dept=str(DEPARTMENT),
        parent=str(uuid.UUID(int=9)),
        kind="a",
        free=-7,
    )

    assert errors == []
    assert values["qty"] == 5 and values["free"] == -7
    assert values["price"] == Decimal("12.5") and values["ok"] is False
    assert values["due"] == date(2027, 1, 10)
    assert values["at"] == datetime(2027, 1, 10, 0, 0, tzinfo=UTC)
    assert values["owner"] == USER and values["dept"] == DEPARTMENT
    assert values["parent"] == uuid.UUID(int=9)


def test_datetime_requires_timezone_but_accepts_offset_and_z() -> None:
    assert only_error("at", "2027-01-01T00:00:00") == [("at", "invalid_type")]
    zulu, _ = create(at="2027-01-01T00:00:00Z")
    assert zulu["at"] == datetime(2027, 1, 1, tzinfo=UTC)
    offset, _ = create(at="2027-01-01T09:30:00+09:30")
    assert offset["at"] == datetime(2027, 1, 1, tzinfo=UTC)
    assert only_error("at", "0001-01-01T00:00:00+08:00") == [("at", "invalid_type")]  # 轉 UTC 溢位


# ---- too_short／too_long ----


def test_length_bounds() -> None:
    assert only_error("note", "a") == [("note", "too_short")]
    assert only_error("note", "a" * 21) == [("note", "too_long")]
    assert only_error("note", "ab") == [] and only_error("note", "a" * 20) == []
    # string 沒寫 max_length 時上限 255（依 Python len 計算）
    assert only_error("uniq", "a" * 255) == []
    assert only_error("uniq", "a" * 256) == [("uniq", "too_long")]
    assert only_error("uniq", "字" * 255) == []
    assert only_error("name", "x" * 61) == [("name", "too_long")]


def test_pattern_after_length_check() -> None:
    assert only_error("code", "AB-12") == []
    assert only_error("code", "ab-12") == [("code", "pattern")]
    assert only_error("code", "AB-12x") == [("code", "pattern")]  # 錨點寫在 pattern 裡
    assert only_error("code", "AB-123456789") == [("code", "too_long")]  # 長度先於 pattern


def test_pattern_is_never_evaluated_on_over_long_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """ReDoS 防護：超過 max_length 的字串不會進到 re.search。"""
    import re

    calls: list[str] = []
    real_search = re.search

    def spy(pattern: str, value: str, *args: Any) -> Any:
        calls.append(value)
        return real_search(pattern, value, *args)

    monkeypatch.setattr(re, "search", spy)
    assert only_error("code", "A" * 10_000) == [("code", "too_long")]
    assert calls == []
    assert only_error("code", "AB-12") == []
    assert calls == ["AB-12"]


def test_pattern_uses_search_semantics() -> None:
    dsl = unit_dsl_json()
    for entity in dsl["entities"]:
        for field in entity["fields"]:
            if field["code"] == "code":
                field["pattern"] = "[0-9]"  # 沒有錨點：只要含數字就算符合
    from jb_one_dsl import load_dsl

    entity = load_dsl(dsl).entities[0]
    assert validate_create(entity, {"name": "a", "code": "x1y"}, CTX)[1] == []
    assert [e.code for e in validate_create(entity, {"name": "a", "code": "xyz"}, CTX)[1]] == [
        "pattern"
    ]


# ---- out_of_range／scale ----


def test_integer_range() -> None:
    assert only_error("qty", 0) == [("qty", "out_of_range")]
    assert only_error("qty", 11) == [("qty", "out_of_range")]
    assert only_error("qty", 1) == [] and only_error("qty", 10) == []
    # 沒寫上下限時以 int64 為界
    assert only_error("free", 2**63 - 1) == [] and only_error("free", -(2**63)) == []
    assert only_error("free", 2**63) == [("free", "out_of_range")]
    assert only_error("free", -(2**63) - 1) == [("free", "out_of_range")]


def test_decimal_range_scale_and_integer_digits() -> None:
    assert only_error("price", "-0.01") == [("price", "out_of_range")]
    assert only_error("price", "1000.01") == [("price", "out_of_range")]
    assert only_error("price", "1000") == [] and only_error("price", "0") == []
    # scale 2：超過兩位小數是 scale；尾端的 0 不算
    assert only_error("price", "1.234") == [("price", "scale")]
    assert only_error("price", "1.230") == [] and only_error("price", "1.20") == []
    assert only_error("price", 1.5) == [] and only_error("price", 3) == []
    # 沒寫 scale 預設 2；沒寫上下限，整數部分最多 18 位（numeric(24,6)）
    assert only_error("ratio", "1.234") == [("ratio", "scale")]
    assert only_error("ratio", "9" * 18 + ".99") == []
    assert only_error("ratio", "1" + "0" * 18) == [("ratio", "out_of_range")]
    assert only_error("ratio", "-" + "1" + "0" * 18) == [("ratio", "out_of_range")]


# ---- invalid_option ----


def test_enum_option() -> None:
    assert only_error("kind", "c") == [("kind", "invalid_option")]
    assert only_error("kind", "A") == [("kind", "invalid_option")]
    assert only_error("kind", "b") == []


# ---- 預設值 ----


def test_defaults_are_applied_only_when_the_key_is_absent() -> None:
    values, errors = create()

    assert errors == []
    assert values["prio"] == "a"  # literal
    assert values["by"] == USER  # current_user
    assert values["bydept"] == DEPARTMENT  # current_user_department
    assert values["stamp"] == NOW  # now（UTC）
    assert values["flag"] is False  # literal false 仍是值
    # key 有出現但值是 null：不套用預設值
    nulls, _ = create(prio=None, by=None, bydept="", stamp=None, day=None, flag=None)
    assert all(nulls[c] is None for c in ("prio", "by", "bydept", "stamp", "day", "flag"))
    # 有給值就用給的
    given, _ = create(prio="b", by=str(DEPARTMENT))
    assert given["prio"] == "b" and given["by"] == DEPARTMENT


def test_today_default_uses_taipei_date() -> None:
    values, _ = create()

    # UTC 是 12/26 20:00，台北已經是 12/27
    assert values["day"] == date(2026, 12, 27)
    assert default_context(USER, DEPARTMENT).today == datetime.now(APP_TIMEZONE).date()


def test_update_does_not_apply_defaults() -> None:
    values, errors = update(name="乙")

    assert errors == [] and values == {"name": "乙"}


def test_required_is_checked_after_defaults() -> None:
    dsl = unit_dsl_json()
    dsl["entities"][0]["fields"][0]["default"] = {"literal": "預設名稱"}
    from jb_one_dsl import load_dsl

    entity = load_dsl(dsl).entities[0]
    values, errors = validate_create(entity, {}, CTX)

    assert errors == [] and values["name"] == "預設名稱"
    assert [e.code for e in validate_create(entity, {"name": None}, CTX)[1]] == ["required"]


# ---- PATCH 只驗證有帶的欄位 ----


def test_update_validates_only_given_fields() -> None:
    values, errors = update(qty=3)

    assert errors == [] and values == {"qty": 3}  # name 沒帶：不檢查必填
    assert sorted(update(qty=0, kind="z", note="a")[1]) == [
        ("kind", "invalid_option"),
        ("note", "too_short"),
        ("qty", "out_of_range"),
    ]


def test_update_null_clears_optional_fields() -> None:
    assert update(qty=None, owner="") == ({"qty": None, "owner": None}, [])


# ---- 其他 ----


def test_errors_are_collected_per_field() -> None:
    values, errors = validate_create(ITEM, {"qty": 99, "kind": "z", "nope": 1, "state": "x"}, CTX)

    assert sorted((e.field, e.code) for e in errors) == sorted(
        [
            ("name", "required"),
            ("qty", "out_of_range"),
            ("kind", "invalid_option"),
            ("nope", "unknown_field"),
            ("state", "not_allowed"),
        ]
    )
    assert all(e.message for e in errors)
    assert values["qty"] is None  # 有錯的欄位不會帶到下一階段


def test_unique_groups() -> None:
    assert unique_groups(ITEM) == [("uniq",), ("pair_a", "pair_b")]
