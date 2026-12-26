"""值的 JSON 格式、history changes，以及並行寫入時的唯一索引錯誤對應（#83）。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from records_dsl import entity_table
from sqlalchemy.exc import IntegrityError

from jb_one_runtime.ddl.sql import index_name
from jb_one_runtime.errors import RuntimeAppError
from jb_one_runtime.records.serialize import (
    changes_payload,
    display_ref_columns,
    format_decimal,
    record_values,
    to_json,
)
from jb_one_runtime.records.service import _unique_violation

ITEM = entity_table("item")
UID = uuid.UUID(int=5)


@pytest.mark.parametrize(
    ("value", "scale", "expected"),
    [
        (Decimal("12.500000"), 1, "12.5"),
        (Decimal("3.000000"), 1, "3.0"),
        (Decimal("3"), 2, "3.00"),
        (Decimal("0.100000"), 2, "0.10"),
        (Decimal("12.345000"), 2, "12.345"),  # DSL 縮小 scale 後的舊資料不截斷
        (Decimal("12.000000"), 0, "12"),
        (Decimal("-0.500000"), 1, "-0.5"),
        (Decimal("1000000"), 2, "1000000.00"),
    ],
)
def test_format_decimal(value: Decimal, scale: int, expected: str) -> None:
    assert format_decimal(value, scale) == expected


def test_value_json_types() -> None:
    f = ITEM.fields
    assert to_json(f["name"], "甲") == "甲"
    assert to_json(f["qty"], 5) == 5
    assert to_json(f["price"], Decimal("12.5")) == "12.50"  # scale 2
    assert to_json(f["ratio"], Decimal("3")) == "3.00"  # 預設 scale 2
    assert to_json(f["ok"], False) is False
    assert to_json(f["due"], date(2027, 1, 10)) == "2027-01-10"
    assert to_json(f["owner"], UID) == str(UID)
    assert to_json(f["kind"], "a") == "a"
    assert to_json(f["name"], None) is None


def test_datetime_is_utc_iso() -> None:
    taipei = datetime(2026, 12, 26, 11, 0, tzinfo=timezone(timedelta(hours=8)))

    assert to_json(ITEM.fields["at"], taipei) == "2026-12-26T03:00:00+00:00"
    assert to_json(ITEM.system["created_at"], datetime(2026, 12, 26, 3, tzinfo=UTC)) == (
        "2026-12-26T03:00:00+00:00"
    )


def test_record_values_cover_declared_and_system_fields() -> None:
    row: dict[str, Any] = {code: None for code in ITEM.fields}
    row.update(
        name="甲",
        state="draft",
        created_by=UID,
        created_department_id=None,
        created_at=datetime(2026, 12, 26, tzinfo=UTC),
        updated_at=datetime(2026, 12, 26, tzinfo=UTC),
        id=UID,
        price=Decimal("1.5"),
    )

    values = record_values(ITEM, row)

    assert list(values)[-5:] == [
        "state",
        "created_by",
        "created_department_id",
        "created_at",
        "updated_at",
    ]
    assert set(values) == set(ITEM.fields) | {
        "state", "created_by", "created_department_id", "created_at", "updated_at"
    }  # fmt: skip
    assert "deleted_at" not in values and "id" not in values
    assert values["price"] == "1.50" and values["created_by"] == str(UID)


def test_display_columns() -> None:
    assert display_ref_columns(ITEM) == [
        "owner",
        "dept",
        "parent",
        "by",
        "bydept",
        "created_by",
        "created_department_id",
    ]


def test_changes_payload_uses_json_values() -> None:
    payload = changes_payload(
        ITEM,
        {
            "price": (Decimal("1"), Decimal("2.5")),
            "owner": (None, UID),
            "due": (date(2027, 1, 1), None),
        },
    )

    assert payload == {
        "price": {"from": "1.00", "to": "2.50"},
        "owner": {"from": None, "to": str(UID)},
        "due": {"from": "2027-01-01", "to": None},
    }


# ---- 唯一索引違規的對應 ----


class FakeDriverError(Exception):
    """像 asyncpg 的錯誤：有 `sqlstate` 與 `constraint_name`。"""

    def __init__(self, sqlstate: str, constraint_name: str | None) -> None:
        super().__init__("duplicate key")
        self.sqlstate = sqlstate
        self.constraint_name = constraint_name


def violation(constraint: str | None, sqlstate: str = "23505") -> IntegrityError:
    # SQLAlchemy 的 asyncpg 方言把驅動錯誤包一層，原始的 asyncpg 錯誤在 `__cause__`
    orig = Exception("wrapped")
    orig.__cause__ = FakeDriverError(sqlstate, constraint)
    return IntegrityError("INSERT", {}, orig)


def details_of(error: RuntimeAppError | None) -> list[tuple[str, str]]:
    assert error is not None and error.status_code == 422
    assert error.code == "VALIDATION_ERROR"
    return [(d["field"], d["code"]) for d in error.details]


def test_unique_violation_maps_single_field_index() -> None:
    name = index_name("item", ["uniq"], True, prefix="ux")

    assert details_of(_unique_violation(ITEM, violation(name))) == [("uniq", "unique")]


def test_unique_violation_maps_composite_index_to_every_field() -> None:
    name = index_name("item", ["pair_a", "pair_b"], True)

    assert details_of(_unique_violation(ITEM, violation(name))) == [
        ("pair_a", "unique"),
        ("pair_b", "unique"),
    ]


def test_unique_violation_unknown_constraint_falls_back_to_record() -> None:
    assert details_of(_unique_violation(ITEM, violation("something_else"))) == [
        ("_record", "unique")
    ]
    assert details_of(_unique_violation(ITEM, violation(None))) == [("_record", "unique")]


def test_other_integrity_errors_are_not_mapped() -> None:
    assert _unique_violation(ITEM, violation("x", sqlstate="23503")) is None  # 外鍵違規
