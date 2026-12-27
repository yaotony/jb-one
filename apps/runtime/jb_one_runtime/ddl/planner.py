"""目標 DSL 與目前狀態（目前 DSL、physical 登錄表）的差異規劃。

planner 是純邏輯：資料檢查（列數、值是否使用中、是否有重複）透過 `DataProbe` 取得，
測試可以用假的 probe；部署時 probe 在 `SET LOCAL ROLE app_<code>_test` 底下查真實資料表。

規則重點：
- **破壞性變更只在資料表有資料時才擋**（blocking）；表是空的時允許套用（空表不會遺失資料）。
- **切回舊版**（目標版本號小於目前測試版本號）時**一律不因資料而擋**，改記成保留（retained）：
  移除的實體或欄位、縮短長度（登錄表保留較寬的定義、不做 DDL）、改成必填、改成唯一或新唯一索引
  有重複（不建立唯一索引）、使用中的列舉選項或簽核狀態被移除。資料照舊，應用層容忍舊值。
  只有型別或關聯實體不同時仍照往前部署的規則（空表重建、有資料就擋），因為欄位型別和舊版不相容。
- 欄位不會被實際 DROP：往前部署時移除欄位在空表也只是保留，physical 裡仍留著該欄位。
- 新 physical ＝ 舊 physical ＋ 目標所有欄位（覆蓋定義）；索引依建立與刪除更新。

**正式環境**（`production=True`，ADR-0020）更嚴格，沒有「空表」與「重設資料」的例外：
- 改型別或關聯實體、縮短長度、既有欄位改成必填或唯一、新唯一索引遇到重複資料：一律擋下
  （表是空的也擋），建議改用新的欄位代碼。
- DSL 拿掉的實體、欄位、列舉選項、簽核狀態：一律保留（不做 DDL，記在 `retained`），不看有沒有資料。
- 切回舊版：同測試環境的規則（只有型別或關聯實體不同會擋，而且不論表是不是空的都擋）。
- 索引：DSL 拿掉的索引照樣 `DROP INDEX`（索引不是資料，留著唯一索引反而會擋住新版允許的寫入）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.contracts import DeployOperation, DestructiveChange, RetainedItem
from jb_one_runtime.ddl.sql import (
    add_column_sql,
    create_index_sql,
    create_table_script,
    drop_index_sql,
    index_name,
    recreate_column_sql,
    widen_column_sql,
)
from jb_one_runtime.ddl.types import (
    Physical,
    PhysicalColumn,
    PhysicalIndex,
    PhysicalTable,
    column_definition,
    varchar_length,
)

SUGGESTION = "改用新的欄位代碼，或在應用程式中心「重設測試資料」後再部署"
PRODUCTION_SUGGESTION = (
    "改用新的欄位代碼（正式環境沒有「重設資料」，欄位代碼一旦用過就不能改作他用；ADR-0020）"
)


class DataProbe(Protocol):
    async def row_count(self, table: str) -> int:
        """資料表的列數（含已軟刪除的列）。"""
        ...

    async def values_in_use(self, table: str, column: str, values: Sequence[str]) -> bool:
        """欄位是否有任何一列使用了這些值。"""
        ...

    async def has_duplicates(self, table: str, columns: Sequence[str]) -> bool:
        """欄位組合是否有重複（只看 `deleted_at IS NULL` 且欄位都不是 NULL 的列）。"""
        ...


@dataclass
class PlanResult:
    operations: list[DeployOperation] = field(default_factory=list)
    destructive: list[DestructiveChange] = field(default_factory=list)
    retained: list[RetainedItem] = field(default_factory=list)
    new_physical: Physical = field(default_factory=Physical)


def _desired_indexes(target: ApplicationDsl) -> dict[str, PhysicalIndex]:
    """目標 DSL 要求的索引（`indexes` 的 ix_、欄位 `unique: true` 的 ux_）。"""
    desired: dict[str, PhysicalIndex] = {}
    for entity in target.entities:
        for index in entity.indexes:
            name = index_name(entity.code, index.fields, index.unique)
            desired[name] = PhysicalIndex(
                entity=entity.code, fields=list(index.fields), unique=index.unique
            )
        for entity_field in entity.fields:
            if entity_field.unique:
                name = index_name(entity.code, [entity_field.code], True, prefix="ux")
                desired[name] = PhysicalIndex(
                    entity=entity.code, fields=[entity_field.code], unique=True
                )
    return desired


class _Planner:
    def __init__(
        self,
        target: ApplicationDsl,
        current: ApplicationDsl | None,
        physical: Physical,
        schema: str,
        is_rollback: bool,
        probe: DataProbe,
        production: bool = False,
    ) -> None:
        self.target = target
        self.current = current
        self.schema = schema
        self.is_rollback = is_rollback
        self.probe = probe
        self.production = production
        self.result = PlanResult(new_physical=physical.model_copy(deep=True))
        self._old_physical = physical
        self._rows: dict[str, int] = {}
        self._create_tables: list[DeployOperation] = []
        self._column_ops: list[DeployOperation] = []
        self._drop_ops: list[DeployOperation] = []
        self._create_index_ops: list[DeployOperation] = []
        self._new_tables: set[str] = set()
        self._unique_added: set[tuple[str, str]] = set()

    # ---- 共用 ----

    async def _row_count(self, entity: str) -> int:
        if entity not in self._rows:
            self._rows[entity] = await self.probe.row_count(entity)
        return self._rows[entity]

    def _retain(self, entity: str, field_code: str | None, message: str) -> None:
        self.result.retained.append(RetainedItem(entity=entity, field=field_code, message=message))

    def _block_or_retain(
        self, entity: str, field_code: str | None, code: str, message: str
    ) -> None:
        """往前部署時擋下；切回舊版時一律不擋，改記成「保留」（資料照舊，應用層容忍舊值）。"""
        if self.is_rollback:
            self._retain(entity, field_code, f"{message}；切回舊版不擋，資料照舊")
            return
        self._block(entity, field_code, code, message)

    def _block(self, entity: str, field_code: str | None, code: str, message: str) -> None:
        self.result.destructive.append(
            DestructiveChange.model_validate(
                {
                    "entity": entity,
                    "field": field_code,
                    "code": code,
                    "message": message,
                    "suggestion": PRODUCTION_SUGGESTION if self.production else SUGGESTION,
                }
            )
        )

    # ---- 主流程 ----

    async def run(self) -> PlanResult:
        desired = _desired_indexes(self.target)
        current_entities = {e.code: e for e in self.current.entities} if self.current else {}
        current_approvals = {a.entity: a for a in self.current.approvals} if self.current else {}
        target_approvals = {a.entity: a for a in self.target.approvals}

        for entity in self.target.entities:
            if entity.code not in self._old_physical.tables:
                self._plan_new_table(entity, desired)
                continue
            await self._plan_existing_table(
                entity,
                current_entities.get(entity.code),
                current_approvals.get(entity.code),
                target_approvals.get(entity.code),
            )

        await self._plan_removed(current_entities)
        await self._plan_indexes(desired)

        self.result.operations = [
            *self._create_tables,
            *self._column_ops,
            *self._drop_ops,
            *self._create_index_ops,
        ]
        return self.result

    # ---- 新實體 ----

    def _plan_new_table(self, entity: m.Entity, desired: dict[str, PhysicalIndex]) -> None:
        columns = {f.code: column_definition(f) for f in entity.fields}
        self.result.new_physical.tables[entity.code] = PhysicalTable(columns=columns)
        self._new_tables.add(entity.code)
        indexes = [
            (name, index.fields, index.unique)
            for name, index in desired.items()
            if index.entity == entity.code
        ]
        self._create_tables.append(
            DeployOperation(
                kind="create_table",
                target=entity.code,
                sql=create_table_script(self.schema, entity.code, columns, indexes),
            )
        )

    # ---- 既有實體 ----

    async def _plan_existing_table(
        self,
        entity: m.Entity,
        current_entity: m.Entity | None,
        current_approval: m.Approval | None,
        target_approval: m.Approval | None,
    ) -> None:
        table = self.result.new_physical.tables[entity.code]
        current_fields = {f.code: f for f in current_entity.fields} if current_entity else {}
        for entity_field in entity.fields:
            new_column = column_definition(entity_field)
            old_column = table.columns.get(entity_field.code)
            if old_column is None:
                table.columns[entity_field.code] = new_column
                self._column_ops.append(
                    DeployOperation(
                        kind="add_column",
                        target=f"{entity.code}.{entity_field.code}",
                        sql=add_column_sql(self.schema, entity.code, entity_field.code, new_column),
                    )
                )
                continue
            table.columns[entity_field.code] = await self._plan_column_change(
                entity.code, entity_field.code, old_column, new_column
            )
            current_field = current_fields.get(entity_field.code)
            if current_field is not None:
                await self._plan_constraints(entity.code, current_field, entity_field)

        if current_approval is not None:
            removed_states = {s.code for s in current_approval.states} - (
                {s.code for s in target_approval.states} if target_approval else set()
            )
            if removed_states and self.production:
                self._retain(
                    entity.code,
                    "state",
                    f"實體 {entity.code} 的簽核狀態 {'、'.join(sorted(removed_states))} "
                    "已不在這一版的 DSL，正式環境保留（資料照舊）",
                )
            elif removed_states and await self.probe.values_in_use(
                entity.code, "state", sorted(removed_states)
            ):
                self._block_or_retain(
                    entity.code,
                    "state",
                    "state_in_use",
                    f"實體 {entity.code} 的簽核狀態 {'、'.join(sorted(removed_states))} "
                    "已有資料使用，不能移除",
                )

    async def _plan_column_change(
        self, entity: str, field_code: str, old: PhysicalColumn, new: PhysicalColumn
    ) -> PhysicalColumn:
        """回傳套用後登錄表要記的欄位定義（切回舊版縮短長度時保留原本較寬的定義）。

        型別或關聯實體不同時，切回舊版也照樣檢查：實體欄位的型別和舊版 DSL 不相容，應用層無法容忍。
        """
        label = f"{entity}.{field_code}"
        if old.type != new.type:
            await self._recreate_or_block(
                entity,
                field_code,
                new,
                "type_changed",
                f"欄位 {label} 的型別從 {old.type} 改成 {new.type}",
            )
        elif old.reference != new.reference:
            await self._recreate_or_block(
                entity,
                field_code,
                new,
                "reference_target_changed",
                f"欄位 {label} 的關聯實體從 {old.reference} 改成 {new.reference}",
            )
        elif old.sql != new.sql:
            old_length, new_length = varchar_length(old.sql), varchar_length(new.sql)
            if old_length is not None and new_length is not None and new_length > old_length:
                self._column_ops.append(
                    DeployOperation(
                        kind="widen_column",
                        target=label,
                        sql=widen_column_sql(self.schema, entity, field_code, new),
                    )
                )
            elif self.is_rollback:
                self._retain(
                    entity,
                    field_code,
                    f"欄位 {label} 在這一版較短（{new_length}），切回舊版不縮短，"
                    f"資料表保留原本的長度 {old_length}",
                )
                return old
            else:
                await self._recreate_or_block(
                    entity,
                    field_code,
                    new,
                    "length_shortened",
                    f"欄位 {label} 的長度從 {old_length} 縮短成 {new_length}",
                )
        return new

    async def _recreate_or_block(
        self, entity: str, field_code: str, new: PhysicalColumn, code: str, message: str
    ) -> None:
        if self.production:
            self._block(entity, field_code, code, f"{message}，正式環境不允許（表是空的也一樣）")
            return
        if await self._row_count(entity) > 0:
            self._block(entity, field_code, code, f"{message}，但資料表已有資料")
            return
        self._column_ops.append(
            DeployOperation(
                kind="recreate_column",
                target=f"{entity}.{field_code}",
                sql=recreate_column_sql(self.schema, entity, field_code, new),
            )
        )

    async def _plan_constraints(
        self, entity: str, current: m.EntityField, target: m.EntityField
    ) -> None:
        """兩邊都有的欄位：必填、唯一、列舉選項的變化。"""
        label = f"{entity}.{target.code}"
        if not current.required and target.required:
            if self.production:
                self._block_or_retain(
                    entity, target.code, "required_added", f"欄位 {label} 改為必填，正式環境不允許"
                )
            elif await self._row_count(entity) > 0:
                self._block_or_retain(
                    entity,
                    target.code,
                    "required_added",
                    f"欄位 {label} 改為必填，但資料表已有資料",
                )
        if not current.unique and target.unique:
            self._unique_added.add((entity, target.code))
        if isinstance(current, m.EnumField) and isinstance(target, m.EnumField):
            removed = {o.value for o in current.options} - {o.value for o in target.options}
            if removed and self.production:
                self._retain(
                    entity,
                    target.code,
                    f"欄位 {label} 的選項 {'、'.join(sorted(removed))} 已不在這一版的 DSL，"
                    "正式環境保留（資料照舊）",
                )
            elif removed and await self.probe.values_in_use(entity, target.code, sorted(removed)):
                self._block_or_retain(
                    entity,
                    target.code,
                    "enum_option_in_use",
                    f"欄位 {label} 的選項 {'、'.join(sorted(removed))} 已有資料使用，不能移除",
                )

    # ---- 被移除的實體與欄位 ----

    async def _plan_removed(self, current_entities: dict[str, m.Entity]) -> None:
        target_entities = {e.code: e for e in self.target.entities}
        for code, current_entity in current_entities.items():
            if code not in self._old_physical.tables:
                continue
            target_entity = target_entities.get(code)
            if target_entity is None:
                await self._removed(code, None)
                continue
            kept = {f.code for f in target_entity.fields}
            for current_field in current_entity.fields:
                if current_field.code not in kept:
                    await self._removed(code, current_field.code)

    async def _removed(self, entity: str, field_code: str | None) -> None:
        label = entity if field_code is None else f"{entity}.{field_code}"
        what = "實體" if field_code is None else "欄位"
        if not self.production and not self.is_rollback and await self._row_count(entity) > 0:
            self._block(
                entity,
                field_code,
                "entity_removed" if field_code is None else "field_removed",
                f"{what} {label} 已從 DSL 移除，但資料表已有資料",
            )
            return
        self._retain(
            entity, field_code, f"{what} {label} 已不在這一版的 DSL，資料表保留它（資料不動）"
        )

    # ---- 索引 ----

    async def _plan_indexes(self, desired: dict[str, PhysicalIndex]) -> None:
        indexes = self.result.new_physical.indexes
        for name, index in desired.items():
            if name in self._old_physical.indexes:
                continue
            indexes[name] = index
            if index.entity in self._new_tables:
                continue  # 隨 create_table 一起建立
            if index.unique and not await self._unique_allowed(index):
                indexes.pop(name)
                continue
            self._create_index_ops.append(
                DeployOperation(
                    kind="create_index",
                    target=name,
                    sql=create_index_sql(
                        self.schema, name, index.entity, index.fields, unique=index.unique
                    ),
                )
            )
        for name in self._old_physical.indexes:
            if name not in desired:
                indexes.pop(name, None)
                self._drop_ops.append(
                    DeployOperation(
                        kind="drop_index", target=name, sql=drop_index_sql(self.schema, name)
                    )
                )

    async def _unique_allowed(self, index: PhysicalIndex) -> bool:
        entity, fields = index.entity, index.fields
        label = f"{entity}.{', '.join(fields)}"
        if len(fields) == 1 and (entity, fields[0]) in self._unique_added:
            if self.production:
                self._block_or_retain(
                    entity, fields[0], "unique_added", f"欄位 {label} 改為唯一，正式環境不允許"
                )
                return False
            if await self._row_count(entity) > 0:
                # 切回舊版時不建立唯一索引、只記成保留
                self._block_or_retain(
                    entity, fields[0], "unique_added", f"欄位 {label} 改為唯一，但資料表已有資料"
                )
                return False
            return True
        if await self.probe.has_duplicates(entity, fields):
            self._block_or_retain(
                entity,
                ", ".join(fields),
                "unique_violation",
                f"{label} 已有重複的資料，不能建立唯一索引",
            )
            return False
        return True


async def plan(
    target: ApplicationDsl,
    current_dsl: ApplicationDsl | None,
    physical: Physical,
    *,
    schema: str,
    is_rollback: bool,
    probe: DataProbe,
    production: bool = False,
) -> PlanResult:
    """規劃把 `current_dsl`（首次部署為 None、physical 為空）變成 `target` 需要的操作。

    `production=True` 套用正式環境的規則（見模組說明，ADR-0020）。
    """
    return await _Planner(
        target, current_dsl, physical, schema, is_rollback, probe, production
    ).run()
