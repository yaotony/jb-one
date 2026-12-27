"""DSL 實體 → SQLAlchemy Core 的 `sa.table`，以及欄位資訊的查表。

識別字（schema、實體、欄位代碼）一律來自 DSL（代碼已經過 Schema 的 `^[a-z][a-z0-9_]*$` 驗證），
由 SQLAlchemy 自動加引號（`order`、`user` 這類保留字也安全）。使用者給的字串只拿來在這裡的
dict 查找，查不到就是不合法；值一律用參數綁定。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.db import AppTarget

UUID_TYPE = postgresql.UUID(as_uuid=True)

# 欄位邏輯型別（DSL 欄位型別，加上系統欄位用的 `id`、`state`）
_SA_TYPES: dict[str, sa.types.TypeEngine[Any]] = {
    "string": sa.String(),
    "text": sa.Text(),
    "integer": sa.BigInteger(),
    "decimal": sa.Numeric(24, 6, asdecimal=True),
    "boolean": sa.Boolean(),
    "date": sa.Date(),
    "datetime": sa.DateTime(timezone=True),
    "enum": sa.String(),
    "reference": UUID_TYPE,
    "user": UUID_TYPE,
    "department": UUID_TYPE,
    "id": UUID_TYPE,
    "state": sa.String(),
}

# 系統欄位（含 id、deleted_at）→ 邏輯型別；與 `SYSTEM_FIELD_TYPES` 一致
SYSTEM_COLUMNS: dict[str, str] = {
    "id": "id",
    "state": "state",
    "created_by": "user",
    "created_department_id": "department",
    "created_at": "datetime",
    "updated_at": "datetime",
    "deleted_at": "datetime",
}
# 出現在 Record.values 的系統欄位（依序）
VALUE_SYSTEM_FIELDS = ("state", "created_by", "created_department_id", "created_at", "updated_at")
# 使用者不可以在 body 帶的欄位
PROTECTED_FIELDS = frozenset(SYSTEM_COLUMNS)
HISTORY_COLUMNS = ("id", "action", "actor_id", "from_state", "to_state", "changes", "comment")


@dataclass(frozen=True)
class FieldSpec:
    """一個欄位（自訂或系統）的邏輯資訊。`field` 是 DSL 宣告，系統欄位為 None。"""

    code: str
    type: str
    field: m.EntityField | None = None

    @property
    def is_system(self) -> bool:
        return self.field is None


@dataclass(frozen=True)
class EntityTable:
    entity: m.Entity
    schema: str
    table: sa.TableClause
    fields: dict[str, FieldSpec]  # 宣告的自訂欄位（依 DSL 順序）
    system: dict[str, FieldSpec]  # 系統欄位（id、state、…、deleted_at）
    approval: m.Approval | None

    @property
    def code(self) -> str:
        return self.entity.code

    def spec(self, code: str) -> FieldSpec | None:
        """自訂或系統欄位（只在 dict 裡查，不碰使用者字串以外的東西）。"""
        return self.fields.get(code) or self.system.get(code)

    def col(self, code: str) -> sa.ColumnClause[object]:
        return self.table.c[code]

    def state_codes(self) -> tuple[str, ...]:
        return tuple(s.code for s in self.approval.states) if self.approval else ()

    def has_state(self) -> bool:
        return self.approval is not None


def build_entity_table(
    dsl: ApplicationDsl, target: AppTarget, entity_code: str
) -> EntityTable | None:
    """實體不存在回 None。`target` 決定 schema（測試 `app_<code>_test`、正式 `app_<code>`）。"""
    entity = next((e for e in dsl.entities if e.code == entity_code), None)
    if entity is None:
        return None
    schema = target.schema
    fields = {f.code: FieldSpec(f.code, f.type, f) for f in entity.fields}
    system = {code: FieldSpec(code, kind) for code, kind in SYSTEM_COLUMNS.items()}
    columns = [sa.column(spec.code, _SA_TYPES[spec.type]) for spec in system.values()]
    columns += [sa.column(spec.code, _SA_TYPES[spec.type]) for spec in fields.values()]
    approval = next((a for a in dsl.approvals if a.entity == entity.code), None)
    return EntityTable(
        entity=entity,
        schema=schema,
        table=sa.table(entity.code, *columns, schema=schema),
        fields=fields,
        system=system,
        approval=approval,
    )


def history_table(target: AppTarget) -> sa.TableClause:
    return sa.table(
        "record_history",
        sa.column("id", sa.BigInteger),
        sa.column("entity", sa.String),
        sa.column("record_id", UUID_TYPE),
        sa.column("action", sa.String),
        sa.column("actor_id", UUID_TYPE),
        sa.column("from_state", sa.String),
        sa.column("to_state", sa.String),
        sa.column("changes", postgresql.JSONB),
        sa.column("comment", sa.Text),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("transition", sa.String),
        sa.column("step_code", sa.String),
        schema=target.schema,
    )


def is_editable(et: EntityTable, state: str | None) -> bool:
    """D3：有簽核流程的實體，目前狀態必須是 `editable: true`；沒有簽核流程不受限。

    `state` 是 NULL（實體後來才加簽核流程，舊記錄沒有狀態）視為可編輯，否則這些記錄永遠改不了。
    """
    if et.approval is None or state is None:
        return True
    return any(s.code == state and s.editable for s in et.approval.states)
