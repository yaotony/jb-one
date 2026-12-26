"""資料列範圍（#83）：`action_scopes`、`scope_condition`、`record_allows`。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from records_dsl import compile_pg, entity_table, unit_dsl

from jb_one_runtime.records.access import action_scopes, record_allows, scope_condition

DSL = unit_dsl()
ITEM = entity_table("item")

P = uuid.UUID(int=1)  # 使用者的部門
C = uuid.UUID(int=2)  # P 的下層
X = uuid.UUID(int=3)  # 無關的部門
ME = uuid.UUID(int=100)
OTHER = uuid.UUID(int=200)


@dataclass(frozen=True)
class Subject:
    user_id: uuid.UUID = ME
    department_id: uuid.UUID = P
    dept_tree_ids: tuple[uuid.UUID, ...] = (P, C)


def row(created_by: uuid.UUID | None, department: uuid.UUID | None) -> dict[str, Any]:
    return {"created_by": created_by, "created_department_id": department}


def sql_of(scopes: frozenset[str]) -> tuple[str, dict[str, Any]]:
    stmt = sa.select(ITEM.table.c.id).where(scope_condition(ITEM.table, scopes, Subject()))
    compiled = compile_pg(stmt)
    return str(compiled), dict(compiled.params)


# ---- action_scopes ----


def test_action_scopes_per_action_for_one_role() -> None:
    assert action_scopes(DSL, "item", {"applicant"}) == {
        "create": frozenset({"own"}),
        "read": frozenset({"own"}),
        "update": frozenset({"own"}),
    }


def test_action_scopes_union_over_roles_per_action() -> None:
    scopes = action_scopes(DSL, "item", {"applicant", "auditor"})

    assert scopes["read"] == frozenset({"own", "department"})  # 聯集，不是只取最寬
    assert scopes["update"] == frozenset({"own"})  # auditor 沒有 update，不影響
    assert scopes["create"] == frozenset({"own"})
    assert "delete" not in scopes


def test_action_scopes_all_roles() -> None:
    scopes = action_scopes(DSL, "item", {"applicant", "auditor", "manager", "it_staff"})

    assert scopes["read"] == frozenset({"own", "department", "department_tree", "all"})
    assert scopes["delete"] == frozenset({"all"})


def test_action_scopes_ignores_other_entities_roles_and_unknown_input() -> None:
    assert action_scopes(DSL, "plain", {"applicant"}) == {}
    assert action_scopes(DSL, "item", set()) == {}
    assert action_scopes(DSL, "item", {"no_such_role"}) == {}
    assert action_scopes(DSL, "no_such_entity", {"applicant"}) == {}


# ---- scope_condition（SQL） ----


def test_all_is_true_and_empty_is_false() -> None:
    all_sql, _ = sql_of(frozenset({"all"}))
    assert "WHERE true" in all_sql or "WHERE 1 = 1" in all_sql
    empty_sql, _ = sql_of(frozenset())
    assert "WHERE false" in empty_sql or "WHERE 1 != 1" in empty_sql


def test_all_wins_over_other_scopes() -> None:
    sql, _ = sql_of(frozenset({"all", "own"}))

    assert "created_by" not in sql


def test_own_department_and_tree_conditions_bind_values() -> None:
    own_sql, own_params = sql_of(frozenset({"own"}))
    assert "item.created_by = " in own_sql and ME in own_params.values()
    dept_sql, dept_params = sql_of(frozenset({"department"}))
    assert "item.created_department_id = " in dept_sql and P in dept_params.values()
    tree_sql, tree_params = sql_of(frozenset({"department_tree"}))
    assert "= ANY (" in tree_sql
    assert [P, C] in tree_params.values()


def test_union_is_or_of_conditions() -> None:
    sql, params = sql_of(frozenset({"own", "department"}))

    assert " OR " in sql
    assert "created_by" in sql and "created_department_id" in sql
    assert ME in params.values() and P in params.values()


def test_scope_condition_works_on_an_alias() -> None:
    alias = ITEM.table.alias("ref_parent")

    condition = scope_condition(alias, frozenset({"own"}), Subject())

    assert "ref_parent.created_by" in str(compile_pg(condition))


# ---- record_allows ----


def test_own() -> None:
    scopes = frozenset({"own"})
    assert record_allows(row(ME, X), scopes, Subject())
    assert not record_allows(row(OTHER, P), scopes, Subject())
    assert not record_allows(row(None, P), scopes, Subject())


def test_department_uses_the_users_current_department() -> None:
    scopes = frozenset({"department"})
    assert record_allows(row(OTHER, P), scopes, Subject())
    assert not record_allows(row(OTHER, C), scopes, Subject())  # 下層部門不算
    assert not record_allows(row(ME, X), scopes, Subject())
    assert not record_allows(row(OTHER, None), scopes, Subject())
    moved = Subject(department_id=X)
    assert record_allows(row(OTHER, X), scopes, moved) and not record_allows(
        row(OTHER, P), scopes, moved
    )


def test_department_tree_includes_own_department_and_descendants() -> None:
    scopes = frozenset({"department_tree"})
    assert record_allows(row(OTHER, P), scopes, Subject())
    assert record_allows(row(OTHER, C), scopes, Subject())
    assert not record_allows(row(OTHER, X), scopes, Subject())
    assert not record_allows(row(ME, None), scopes, Subject())  # 沒有部門的記錄不在樹內
    # 沒帶樹的 id 時至少包含自己的部門
    assert record_allows(row(OTHER, P), scopes, Subject(dept_tree_ids=()))


def test_all_and_empty() -> None:
    assert record_allows(row(OTHER, X), frozenset({"all"}), Subject())
    assert record_allows(row(None, None), frozenset({"all"}), Subject())
    assert not record_allows(row(ME, P), frozenset(), Subject())


def test_union_sees_own_elsewhere_and_department_colleagues() -> None:
    """own＋department：自己建立（但在別的部門）與本部門其他人建立的都看得到，其餘看不到。"""
    scopes = frozenset({"own", "department"})

    assert record_allows(row(ME, X), scopes, Subject())  # 自己建立、但在別的部門
    assert record_allows(row(OTHER, P), scopes, Subject())  # 本部門其他人建立
    assert not record_allows(row(OTHER, C), scopes, Subject())
    assert not record_allows(row(OTHER, X), scopes, Subject())


def test_union_with_tree_and_own() -> None:
    scopes = frozenset({"own", "department_tree"})

    assert record_allows(row(ME, X), scopes, Subject())
    assert record_allows(row(OTHER, C), scopes, Subject())
    assert not record_allows(row(OTHER, X), scopes, Subject())


def test_is_editable_follows_state_flags_and_treats_null_state_as_editable() -> None:
    from jb_one_runtime.records.tables import is_editable

    item = entity_table("item")  # 有簽核流程：draft 可編輯、done 不可
    assert is_editable(item, "draft") is True
    assert is_editable(item, "done") is False
    assert is_editable(item, "unknown_state") is False
    # 實體後來才加簽核流程：舊記錄的 state 是 NULL，視為可編輯
    assert is_editable(item, None) is True
