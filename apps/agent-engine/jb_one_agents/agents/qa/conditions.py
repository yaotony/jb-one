"""在產生測試時預測 DSL 條件的結果（三值邏輯，P5-b1 #75）。

語意照 `docs/APPLICATION_DSL.md`「條件語法」的執行規則：`eq`、`in` 遇到 null 為 false；`ne`、
`not_in` 遇到 null 為 true；比較、`contains`、`within` 遇到 null 為 false；`is_empty` 是 null 或
空字串。值是 `SET`（有值但不知道是什麼，例如 `now` 帶入的時間）或 id 佔位字串時，只有
`is_empty`／`is_not_empty` 可以預測，其他回 None（無法預測，呼叫端把案例標成 skipped）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jb_one_dsl.v1_0 import models as m


class _Set:
    """有值、但產生測試時不知道確切的值。"""

    def __repr__(self) -> str:
        return "SET"


SET: Any = _Set()


def _opaque(value: Any) -> bool:
    return value is SET or (isinstance(value, str) and value.startswith("$"))


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _compare(op: str, left: Any, right: Any) -> bool | None:
    a, b = _number(left), _number(right)
    if a is None or b is None:
        if isinstance(left, str) and isinstance(right, str):
            a_s, b_s = left, right
            return {
                "gt": a_s > b_s,
                "gte": a_s >= b_s,
                "lt": a_s < b_s,
                "lte": a_s <= b_s,
            }[op]
        return None
    return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]


def _equal(left: Any, right: Any) -> bool:
    a, b = _number(left), _number(right)
    if a is not None and b is not None:
        return a == b
    return bool(left == right)


def _field(condition: m.FieldCondition, values: Mapping[str, Any]) -> bool | None:
    value = values.get(condition.field)
    op = condition.op
    if op in ("is_empty", "is_not_empty"):
        empty = value is None or value == ""
        return empty if op == "is_empty" else not empty
    if _opaque(value):
        return None
    if op == "within":
        return False if value is None else None
    if value is None:
        return op in ("ne", "not_in")
    target = condition.value
    if op == "eq":
        return _equal(value, target)
    if op == "ne":
        return not _equal(value, target)
    if op in ("in", "not_in"):
        items = list(target) if isinstance(target, list) else []
        found = any(_equal(value, item) for item in items)
        return found if op == "in" else not found
    if op in ("gt", "gte", "lt", "lte"):
        return _compare(op, value, target)
    if op == "contains":
        if not isinstance(value, str) or not isinstance(target, str):
            return None
        return target.lower() in value.lower()
    return None


def evaluate(condition: Any, values: Mapping[str, Any]) -> bool | None:
    """True／False，或 None（無法預測）。`condition` 是 None 時一律成立。"""
    if condition is None:
        return True
    if isinstance(condition, m.FieldCondition):
        return _field(condition, values)
    if isinstance(condition, m.AndCondition):
        results = [evaluate(c, values) for c in condition.and_]
        if any(r is False for r in results):
            return False
        return None if any(r is None for r in results) else True
    if isinstance(condition, m.OrCondition):
        results = [evaluate(c, values) for c in condition.or_]
        if any(r is True for r in results):
            return True
        return None if any(r is None for r in results) else False
    if isinstance(condition, m.NotCondition):
        inner = evaluate(condition.not_, values)
        return None if inner is None else not inner
    return None
