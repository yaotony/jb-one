"""值 → JSON 的格式（規格 1.1），以及記錄、異動紀錄的組裝。

string／text／enum／state → 字串；integer → 數字；decimal → 字串（依 scale 補齊小數位）；
boolean → bool；date → `YYYY-MM-DD`；datetime → ISO 8601 UTC（`...+00:00`）；
reference／user／department／id → uuid 字串；沒有值 → null。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.records.tables import VALUE_SYSTEM_FIELDS, EntityTable, FieldSpec
from jb_one_runtime.records.validation import DEFAULT_DECIMAL_SCALE

UUID_TYPES = frozenset({"reference", "user", "department", "id"})
# 這些型別的值要另外查名稱（顯示用）
DISPLAY_TYPES = frozenset({"reference", "user", "department"})


def format_decimal(value: Decimal, scale: int) -> str:
    """`format(value, "f")` 後依 scale 補齊（或去掉多餘的尾端 0）：scale 1 → `12.5`、`3.0`。"""
    text = format(value, "f")
    integer, _, fraction = text.partition(".")
    fraction = fraction.rstrip("0").ljust(scale, "0")
    return f"{integer}.{fraction}" if fraction else integer


def to_json(spec: FieldSpec, value: Any) -> Any:
    if value is None:
        return None
    kind = spec.type
    if kind == "decimal":
        scale = DEFAULT_DECIMAL_SCALE
        if isinstance(spec.field, m.DecimalField) and spec.field.scale is not None:
            scale = spec.field.scale
        return format_decimal(Decimal(value), scale)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def record_values(et: EntityTable, row: Mapping[str, Any]) -> dict[str, Any]:
    """DSL 宣告的全部自訂欄位，加上系統欄位 state、created_by、…（不含 deleted_at）。"""
    values = {code: to_json(spec, row[code]) for code, spec in et.fields.items()}
    for code in VALUE_SYSTEM_FIELDS:
        values[code] = to_json(et.system[code], row[code])
    return values


def display_ref_columns(et: EntityTable) -> list[str]:
    """出現在 `display` 的欄位代碼：user、department、reference 欄位與兩個建立者系統欄位。"""
    codes = [code for code, spec in et.fields.items() if spec.type in DISPLAY_TYPES]
    return [*codes, "created_by", "created_department_id"]


def changes_payload(et: EntityTable, changes: Mapping[str, tuple[Any, Any]]) -> dict[str, Any]:
    """`record_history.changes`：`{field: {"from": v, "to": v}}`（值是 JSON 格式）。"""
    return {
        code: {"from": to_json(et.fields[code], old), "to": to_json(et.fields[code], new)}
        for code, (old, new) in changes.items()
    }
