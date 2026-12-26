"""DSL 欄位型別 → PostgreSQL 型別，以及「physical 登錄表」的資料模型。

`physical` 記錄每個應用 schema 實際建出來的資料表、欄位與索引，存在 `schema_meta.physical`；
planner 比對它與目標 DSL 的差異（被移除的欄位保留在 physical 裡，不實際刪除）。
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from jb_one_dsl.v1_0 import models as m

DEFAULT_STRING_LENGTH = 255
DECIMAL_SQL = "numeric(24,6)"
_VARCHAR_RE = re.compile(r"^varchar\((\d+)\)$")


class PhysicalColumn(BaseModel):
    type: str
    sql: str
    reference: str | None = None


class PhysicalTable(BaseModel):
    columns: dict[str, PhysicalColumn] = Field(default_factory=dict)


class PhysicalIndex(BaseModel):
    entity: str
    fields: list[str]
    unique: bool = False


class Physical(BaseModel):
    tables: dict[str, PhysicalTable] = Field(default_factory=dict)
    indexes: dict[str, PhysicalIndex] = Field(default_factory=dict)


_SIMPLE_TYPES: dict[str, str] = {
    "text": "text",
    "integer": "bigint",
    "decimal": DECIMAL_SQL,
    "boolean": "boolean",
    "date": "date",
    "datetime": "timestamptz",
    "enum": "varchar(100)",
    "reference": "uuid",
    "user": "uuid",
    "department": "uuid",
}


def sql_type(field: m.EntityField) -> str:
    """欄位的 SQL 型別（string 依 `max_length`，沒給用 255）。"""
    if isinstance(field, m.StringField):
        return f"varchar({field.max_length or DEFAULT_STRING_LENGTH})"
    return _SIMPLE_TYPES[field.type]


def column_definition(field: m.EntityField) -> PhysicalColumn:
    return PhysicalColumn(
        type=field.type,
        sql=sql_type(field),
        reference=field.entity if isinstance(field, m.ReferenceField) else None,
    )


def varchar_length(sql: str) -> int | None:
    """`varchar(n)` 的 n；不是 varchar 回 None。"""
    match = _VARCHAR_RE.fullmatch(sql)
    return int(match.group(1)) if match else None
