"""差異規劃（planner）規則表（#82）：用假的 `DataProbe`，不需要資料庫。

每個測試對應規則表的一列；`DSL` 以最小的實體清單組成，必要時才加簽核。
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from jb_one_dsl import ApplicationDsl, load_dsl
from jb_one_runtime.ddl.planner import SUGGESTION, PlanResult, plan
from jb_one_runtime.ddl.sql import index_name
from jb_one_runtime.ddl.types import Physical

SCHEMA = "app_demo_test"


@dataclass
class FakeProbe:
    rows: dict[str, int] = field(default_factory=dict)
    in_use: set[tuple[str, str, str]] = field(default_factory=set)
    duplicates: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)

    async def row_count(self, table: str) -> int:
        return self.rows.get(table, 0)

    async def values_in_use(self, table: str, column: str, values: Sequence[str]) -> bool:
        return any((table, column, value) in self.in_use for value in values)

    async def has_duplicates(self, table: str, columns: Sequence[str]) -> bool:
        return (table, tuple(columns)) in self.duplicates


def string(code: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "name": code, "type": "string", **extra}


def entity(
    code: str, fields: list[dict[str, Any]], indexes: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {"code": code, "name": code, "fields": fields, "indexes": indexes or []}


def approval(entity_code: str, states: list[str]) -> dict[str, Any]:
    return {
        "entity": entity_code,
        "initial_state": "draft",
        "states": [{"code": code, "name": code} for code in states],
        "transitions": [
            {"code": "go", "name": "前進", "from": ["draft"], "to": "done", "roles": ["staff"]}
        ],
    }


def make_dsl(
    entities: list[dict[str, Any]], approvals: list[dict[str, Any]] | None = None
) -> ApplicationDsl:
    return load_dsl(
        {
            "dsl_version": "1.0",
            "app": {"code": "demo", "name": "示範"},
            "roles": [{"code": "staff", "name": "員工", "default": True}],
            # DSL 至少要有一個頁面：固定放一個 anchor 實體與它的列表頁，所有測試共用
            "entities": [*entities, entity("anchor", [string("n")])],
            "pages": [
                {
                    "code": "anchor_list",
                    "type": "list",
                    "title": "anchor",
                    "entity": "anchor",
                    "columns": ["n"],
                }
            ],
            "menu": [],
            "permissions": [],
            "approvals": approvals or [],
            "dashboards": [],
            "services": [],
        }
    )


def base_entities() -> list[dict[str, Any]]:
    return [
        entity(
            "ticket",
            [
                string("title", max_length=100),
                {"code": "note", "name": "備註", "type": "text"},
                {"code": "qty", "name": "數量", "type": "integer"},
                {
                    "code": "kind",
                    "name": "種類",
                    "type": "enum",
                    "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
                },
            ],
        )
    ]


async def deployed(dsl: ApplicationDsl) -> Physical:
    """首次部署（沒有資料）後的 physical。"""
    result = await plan(dsl, None, Physical(), schema=SCHEMA, is_rollback=False, probe=FakeProbe())
    assert result.destructive == []
    return result.new_physical


async def replan(
    current: ApplicationDsl,
    target: ApplicationDsl,
    probe: FakeProbe | None = None,
    *,
    rollback: bool = False,
    physical: Physical | None = None,
) -> PlanResult:
    return await plan(
        target,
        current,
        physical if physical is not None else await deployed(current),
        schema=SCHEMA,
        is_rollback=rollback,
        probe=probe or FakeProbe(),
    )


def variant(mutate: Any) -> tuple[ApplicationDsl, ApplicationDsl]:
    """（目前 DSL, 修改後的目標 DSL）。"""
    before = base_entities()
    after = copy.deepcopy(before)
    mutate(after)
    return make_dsl(before), make_dsl(after)


def kinds(result: PlanResult) -> list[str]:
    return [op.kind for op in result.operations]


def field_of(
    entities: list[dict[str, Any]], code: str, entity_code: str = "ticket"
) -> dict[str, Any]:
    entity_dict = next(e for e in entities if e["code"] == entity_code)
    field: dict[str, Any] = next(f for f in entity_dict["fields"] if f["code"] == code)
    return field


# ---- 首次建立 ----


async def test_first_deploy_creates_every_table_with_system_columns_and_indexes() -> None:
    dsl = make_dsl(
        [
            entity("order", [string("user", unique=True), string("name")], [{"fields": ["name"]}]),
            entity("line", [string("sku")]),
        ]
    )

    result = await plan(dsl, None, Physical(), schema=SCHEMA, is_rollback=False, probe=FakeProbe())

    assert kinds(result) == ["create_table"] * 3
    assert [op.target for op in result.operations] == ["order", "line", "anchor"]
    sql = result.operations[0].sql
    # 保留字的實體與欄位代碼都加雙引號
    assert f'CREATE TABLE "{SCHEMA}"."order"' in sql and '"user" varchar(255) NULL' in sql
    assert '"id" uuid PRIMARY KEY DEFAULT gen_random_uuid()' in sql
    assert '"created_by" uuid NOT NULL' in sql and '"state" varchar(48) NULL' in sql
    assert '"deleted_at" timestamptz NULL' in sql
    # 系統索引、一般索引、欄位唯一索引（唯一索引加 WHERE deleted_at IS NULL）
    assert sql.count("CREATE INDEX") == 3 and sql.count("CREATE UNIQUE INDEX") == 1
    assert 'WHERE "deleted_at" IS NULL' in sql
    assert index_name("order", ["user"], True, prefix="ux") in sql
    assert index_name("order", ["name"], False) in sql
    assert index_name("order", ["created_by"], False, prefix="sx") in sql
    assert result.destructive == [] and result.retained == []
    assert set(result.new_physical.tables) == {"order", "line", "anchor"}
    assert set(result.new_physical.indexes) == {
        index_name("order", ["user"], True, prefix="ux"),
        index_name("order", ["name"], False),
    }
    column = result.new_physical.tables["order"].columns["name"]
    assert (column.type, column.sql, column.reference) == ("string", "varchar(255)", None)


async def test_type_mapping() -> None:
    dsl = make_dsl(
        [
            entity(
                "t",
                [
                    string("s", max_length=40),
                    {"code": "tx", "name": "x", "type": "text"},
                    {"code": "i", "name": "x", "type": "integer"},
                    {"code": "d", "name": "x", "type": "decimal"},
                    {"code": "b", "name": "x", "type": "boolean"},
                    {"code": "dt", "name": "x", "type": "date"},
                    {"code": "ts", "name": "x", "type": "datetime"},
                    {
                        "code": "e",
                        "name": "x",
                        "type": "enum",
                        "options": [{"value": "a", "label": "A"}],
                    },
                    {"code": "u", "name": "x", "type": "user"},
                    {"code": "dp", "name": "x", "type": "department"},
                    {"code": "r", "name": "x", "type": "reference", "entity": "t"},
                ],
            )
        ]
    )
    physical = await deployed(dsl)
    sqls = {code: column.sql for code, column in physical.tables["t"].columns.items()}
    assert sqls == {
        "s": "varchar(40)",
        "tx": "text",
        "i": "bigint",
        "d": "numeric(24,6)",
        "b": "boolean",
        "dt": "date",
        "ts": "timestamptz",
        "e": "varchar(100)",
        "u": "uuid",
        "dp": "uuid",
        "r": "uuid",
    }
    assert physical.tables["t"].columns["r"].reference == "t"


# ---- 加欄位、加實體、加索引 ----


async def test_add_field_add_entity_and_add_index() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        entities[0]["fields"].append(string("extra"))
        entities[0]["indexes"].append({"fields": ["qty"]})
        entities.append(entity("other", [string("name")]))

    current, target = variant(mutate)
    # 即使有資料，加法都允許
    result = await replan(current, target, FakeProbe(rows={"ticket": 5}))

    assert kinds(result) == ["create_table", "add_column", "create_index"]
    assert result.operations[1].target == "ticket.extra"
    assert (
        result.operations[1].sql
        == f'ALTER TABLE "{SCHEMA}"."ticket" ADD COLUMN "extra" varchar(255) NULL'
    )
    assert result.operations[2].sql.startswith('CREATE INDEX "ix_ticket_')
    assert result.destructive == []
    assert "extra" in result.new_physical.tables["ticket"].columns
    assert "other" in result.new_physical.tables


async def test_identical_target_plans_nothing() -> None:
    current, target = variant(lambda entities: None)
    result = await replan(current, target, FakeProbe(rows={"ticket": 9}))
    assert result.operations == [] and result.destructive == [] and result.retained == []


# ---- 型別、長度 ----


async def test_widen_string_is_allowed_even_with_data() -> None:
    current, target = variant(lambda e: field_of(e, "title").update(max_length=300))

    result = await replan(current, target, FakeProbe(rows={"ticket": 7}))

    assert kinds(result) == ["widen_column"]
    assert result.operations[0].sql == (
        f'ALTER TABLE "{SCHEMA}"."ticket" ALTER COLUMN "title" TYPE varchar(300)'
    )
    assert result.new_physical.tables["ticket"].columns["title"].sql == "varchar(300)"


async def test_type_change_blocks_with_data_and_recreates_when_empty() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        for key in ("max_length",):
            field_of(entities, "title").pop(key, None)
        field_of(entities, "title")["type"] = "integer"

    current, target = variant(mutate)

    blocked = await replan(current, target, FakeProbe(rows={"ticket": 1}))
    assert kinds(blocked) == []
    [change] = blocked.destructive
    assert (change.entity, change.field, change.code) == ("ticket", "title", "type_changed")
    assert "欄位 ticket.title 的型別從 string 改成 integer" in change.message
    assert change.suggestion == SUGGESTION

    empty = await replan(current, target)
    assert empty.destructive == []
    assert kinds(empty) == ["recreate_column"]
    assert empty.operations[0].sql == (
        f'ALTER TABLE "{SCHEMA}"."ticket" ALTER COLUMN "title" TYPE bigint USING NULL::bigint'
    )
    assert empty.new_physical.tables["ticket"].columns["title"].type == "integer"


async def test_shorten_string_blocks_with_data_and_recreates_when_empty() -> None:
    current, target = variant(lambda e: field_of(e, "title").update(max_length=20))

    blocked = await replan(current, target, FakeProbe(rows={"ticket": 2}))
    [change] = blocked.destructive
    assert change.code == "length_shortened" and "100" in change.message and "20" in change.message
    assert blocked.operations == []

    empty = await replan(current, target)
    assert kinds(empty) == ["recreate_column"] and empty.destructive == []
    assert "varchar(20) USING NULL::varchar(20)" in empty.operations[0].sql


async def test_reference_target_change() -> None:
    before = [
        entity("a", [string("n")]),
        entity("b", [string("n")]),
        entity("c", [{"code": "link", "name": "x", "type": "reference", "entity": "a"}]),
    ]
    after = copy.deepcopy(before)
    after[2]["fields"][0]["entity"] = "b"
    current, target = make_dsl(before), make_dsl(after)

    blocked = await replan(current, target, FakeProbe(rows={"c": 1}))
    [change] = blocked.destructive
    assert (change.entity, change.field, change.code) == ("c", "link", "reference_target_changed")
    assert kinds(await replan(current, target)) == ["recreate_column"]


# ---- 移除欄位或實體 ----


async def test_removed_field_blocks_with_data_and_is_retained_when_empty() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        entities[0]["fields"] = [f for f in entities[0]["fields"] if f["code"] != "note"]

    current, target = variant(mutate)

    blocked = await replan(current, target, FakeProbe(rows={"ticket": 1}))
    [change] = blocked.destructive
    assert (change.entity, change.field, change.code) == ("ticket", "note", "field_removed")

    empty = await replan(current, target)
    assert empty.destructive == [] and empty.operations == []
    [kept] = empty.retained
    assert (kept.entity, kept.field) == ("ticket", "note")
    # 新 physical 仍保留被移除的欄位
    assert "note" in empty.new_physical.tables["ticket"].columns


async def test_removed_entity_blocks_with_data_and_is_retained_when_empty() -> None:
    before = [entity("a", [string("n")]), entity("b", [string("n")])]
    current, target = make_dsl(before), make_dsl(before[:1])

    blocked = await replan(current, target, FakeProbe(rows={"b": 3}))
    [change] = blocked.destructive
    assert (change.entity, change.field, change.code) == ("b", None, "entity_removed")

    empty = await replan(current, target)
    assert empty.destructive == [] and empty.operations == []
    assert [(r.entity, r.field) for r in empty.retained] == [("b", None)]
    assert "b" in empty.new_physical.tables


async def test_rollback_always_retains_removed_items() -> None:
    before = [entity("a", [string("n"), string("old")]), entity("b", [string("n")])]
    after = [entity("a", [string("n")])]
    current, target = make_dsl(before), make_dsl(after)

    result = await replan(current, target, FakeProbe(rows={"a": 10, "b": 10}), rollback=True)

    assert result.destructive == [] and result.operations == []
    assert {(r.entity, r.field) for r in result.retained} == {("a", "old"), ("b", None)}
    assert "old" in result.new_physical.tables["a"].columns


# ---- 切回舊版一律不因資料而擋 ----


async def test_rollback_keeps_wider_length_without_ddl() -> None:
    """v1 長度 100 → v2 放寬到 200（有資料）→ 切回 v1：不縮短、登錄表保留 200。"""
    v1, v2 = variant(lambda e: field_of(e, "title").update(max_length=200))
    widened = await replan(v1, v2, FakeProbe(rows={"ticket": 5}))
    assert kinds(widened) == ["widen_column"]

    back = await replan(
        v2, v1, FakeProbe(rows={"ticket": 5}), rollback=True, physical=widened.new_physical
    )

    assert back.destructive == [] and back.operations == []
    [kept] = back.retained
    assert (kept.entity, kept.field) == ("ticket", "title") and "200" in kept.message
    assert back.new_physical.tables["ticket"].columns["title"].sql == "varchar(200)"


async def test_rollback_to_required_is_retained() -> None:
    """v1 必填 → v2 改選填 → 切回 v1（有資料）：不擋。"""
    v2, v1 = variant(lambda e: field_of(e, "title").update(required=True))
    # variant 的 before 是選填（當作 v2）、after 是必填（當作 v1）
    back = await replan(v2, v1, FakeProbe(rows={"ticket": 3}), rollback=True)

    assert back.destructive == [] and back.operations == []
    assert [(r.field, "切回舊版不擋" in r.message) for r in back.retained] == [("title", True)]


async def test_rollback_to_unique_is_retained_without_index() -> None:
    v2, v1 = variant(lambda e: field_of(e, "title").update(unique=True))

    back = await replan(v2, v1, FakeProbe(rows={"ticket": 3}), rollback=True)

    assert back.destructive == [] and back.operations == []
    assert [r.field for r in back.retained] == ["title"]
    assert index_name("ticket", ["title"], True, prefix="ux") not in back.new_physical.indexes


async def test_rollback_with_duplicates_for_new_unique_index_is_retained() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        entities[0]["indexes"].append({"fields": ["title", "qty"], "unique": True})

    v2, v1 = variant(mutate)
    back = await replan(
        v2,
        v1,
        FakeProbe(rows={"ticket": 4}, duplicates={("ticket", ("title", "qty"))}),
        rollback=True,
    )

    assert back.destructive == [] and back.operations == []
    assert back.retained and back.retained[0].entity == "ticket"


async def test_rollback_removing_enum_option_in_use_is_retained() -> None:
    """v2 新增 enum 選項 c 且已有資料使用 → 切回 v1（沒有 c）：不擋。"""

    def mutate(entities: list[dict[str, Any]]) -> None:
        field_of(entities, "kind")["options"].append({"value": "c", "label": "C"})

    v1, v2 = variant(mutate)
    probe = FakeProbe(rows={"ticket": 2}, in_use={("ticket", "kind", "c")})
    forward = await replan(v2, v1, probe)  # 往前部署成「拿掉 c」會擋
    assert [c.code for c in forward.destructive] == ["enum_option_in_use"]

    back = await replan(v2, v1, probe, rollback=True)

    assert back.destructive == [] and back.operations == []
    [kept] = back.retained
    assert kept.field == "kind" and "c" in kept.message


async def test_rollback_removing_state_in_use_is_retained() -> None:
    entities = [entity("ticket", [string("title")])]
    v1 = make_dsl(entities, [approval("ticket", ["draft", "done"])])
    v2 = make_dsl(entities, [approval("ticket", ["draft", "pending", "done"])])
    probe = FakeProbe(rows={"ticket": 2}, in_use={("ticket", "state", "pending")})

    back = await replan(v2, v1, probe, rollback=True)

    assert back.destructive == [] and back.operations == []
    [kept] = back.retained
    assert (kept.entity, kept.field) == ("ticket", "state") and "pending" in kept.message


async def test_rollback_still_checks_type_changes() -> None:
    """型別不同時舊版 DSL 無法使用該欄位，切回也照樣檢查（有資料就擋）。"""
    v2, v1 = variant(lambda e: field_of(e, "qty").update(type="string"))

    back = await replan(v2, v1, FakeProbe(rows={"ticket": 1}), rollback=True)

    assert [c.code for c in back.destructive] == ["type_changed"]


# ---- 必填、唯一 ----


async def test_required_added_blocks_with_data_and_is_allowed_when_empty() -> None:
    current, target = variant(lambda e: field_of(e, "title").update(required=True))

    blocked = await replan(current, target, FakeProbe(rows={"ticket": 1}))
    [change] = blocked.destructive
    assert (change.field, change.code) == ("title", "required_added")

    empty = await replan(current, target)
    assert empty.destructive == [] and empty.operations == []  # 不做 DDL


async def test_unique_added_blocks_with_data_and_creates_unique_index_when_empty() -> None:
    current, target = variant(lambda e: field_of(e, "title").update(unique=True))

    blocked = await replan(current, target, FakeProbe(rows={"ticket": 1}))
    [change] = blocked.destructive
    assert (change.field, change.code) == ("title", "unique_added")

    empty = await replan(current, target)
    assert kinds(empty) == ["create_index"]
    name = index_name("ticket", ["title"], True, prefix="ux")
    assert empty.operations[0].target == name and name.startswith("ux_ticket_")
    assert empty.operations[0].sql == (
        f'CREATE UNIQUE INDEX "{name}" ON "{SCHEMA}"."ticket" ("title") WHERE "deleted_at" IS NULL'
    )
    assert name in empty.new_physical.indexes


async def test_new_unique_index_on_existing_table_checks_duplicates() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        entities[0]["indexes"].append({"fields": ["title", "qty"], "unique": True})

    current, target = variant(mutate)

    clean = await replan(current, target, FakeProbe(rows={"ticket": 4}))
    assert kinds(clean) == ["create_index"] and clean.destructive == []
    assert clean.operations[0].sql.startswith("CREATE UNIQUE INDEX")

    dirty = await replan(
        current, target, FakeProbe(rows={"ticket": 4}, duplicates={("ticket", ("title", "qty"))})
    )
    [change] = dirty.destructive
    assert change.code == "unique_violation" and change.entity == "ticket"
    assert dirty.operations == []


# ---- 列舉選項、簽核狀態 ----


async def test_removed_enum_option_in_use_blocks_otherwise_allowed() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        field_of(entities, "kind")["options"] = [{"value": "a", "label": "A"}]

    current, target = variant(mutate)

    in_use = await replan(current, target, FakeProbe(in_use={("ticket", "kind", "b")}))
    [change] = in_use.destructive
    assert (change.field, change.code) == ("kind", "enum_option_in_use") and "b" in change.message

    unused = await replan(current, target, FakeProbe(in_use={("ticket", "kind", "a")}))
    assert unused.destructive == [] and unused.operations == []


async def test_removed_approval_state_in_use_blocks_otherwise_allowed() -> None:
    entities = [entity("ticket", [string("title")])]
    current = make_dsl(entities, [approval("ticket", ["draft", "pending", "done"])])
    fewer = make_dsl(entities, [approval("ticket", ["draft", "done"])])
    none = make_dsl(entities)

    for target in (fewer, none):  # 拿掉一個狀態、整個簽核拿掉
        in_use = await replan(current, target, FakeProbe(in_use={("ticket", "state", "pending")}))
        [change] = in_use.destructive
        assert (change.entity, change.field, change.code) == ("ticket", "state", "state_in_use")
        unused = await replan(current, target, FakeProbe(in_use={("ticket", "state", "unrelated")}))
        assert unused.destructive == [] and unused.operations == []


# ---- 索引移除 ----


async def test_index_and_unique_removal_drop_indexes() -> None:
    before = [
        entity("ticket", [string("title", unique=True), string("code")], [{"fields": ["code"]}])
    ]
    after = [entity("ticket", [string("title"), string("code")])]
    current, target = make_dsl(before), make_dsl(after)

    result = await replan(current, target, FakeProbe(rows={"ticket": 3}))

    assert kinds(result) == ["drop_index", "drop_index"]
    names = {op.target for op in result.operations}
    assert names == {
        index_name("ticket", ["title"], True, prefix="ux"),
        index_name("ticket", ["code"], False),
    }
    assert all(op.sql.startswith(f'DROP INDEX IF EXISTS "{SCHEMA}"."') for op in result.operations)
    assert result.new_physical.indexes == {}
    assert result.destructive == []


# ---- 不做 DDL 的變更 ----


async def test_non_structural_changes_make_no_ddl() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        field_of(entities, "title")["default"] = {"literal": "x"}
        field_of(entities, "note")["max_length"] = 999
        field_of(entities, "qty").update(min=0, max=50)
        entities[0]["name"] = "改名"

    before = base_entities()
    before[0]["fields"].append({"code": "price", "name": "價", "type": "decimal", "scale": 1})
    after = copy.deepcopy(before)
    mutate(after)
    after[0]["fields"][-1]["scale"] = 4
    current, target = make_dsl(before), make_dsl(after)

    result = await replan(current, target, FakeProbe(rows={"ticket": 1}))

    assert result.operations == [] and result.destructive == [] and result.retained == []


# ---- 新 physical ----


async def test_new_physical_overrides_definitions_and_keeps_removed_columns() -> None:
    def mutate(entities: list[dict[str, Any]]) -> None:
        entities[0]["fields"] = [f for f in entities[0]["fields"] if f["code"] != "note"]
        field_of(entities, "title").update(max_length=500)
        entities[0]["fields"].append(string("extra", max_length=10))
        entities[0]["indexes"].append({"fields": ["extra"]})

    current, target = variant(mutate)
    result = await replan(current, target)  # 空表：note 被保留

    columns = result.new_physical.tables["ticket"].columns
    assert set(columns) == {"title", "note", "qty", "kind", "extra"}
    assert columns["title"].sql == "varchar(500)" and columns["extra"].sql == "varchar(10)"
    assert list(result.new_physical.indexes) == [index_name("ticket", ["extra"], False)]
    # 舊的 physical 不被修改
    assert (await deployed(current)).tables["ticket"].columns["title"].sql == "varchar(100)"
    assert kinds(result) == ["widen_column", "add_column", "create_index"]


@pytest.mark.parametrize("name", ["ticket", "order", "a" * 40])
async def test_index_names_fit_the_postgres_identifier_limit(name: str) -> None:
    for prefix in ("ix", "ux", "sx"):
        assert len(index_name(name, ["some_field"], False, prefix=prefix)) <= 63
