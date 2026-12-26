"""列表查詢參數的解析與白名單。

使用者給的欄位名稱只拿來在白名單（由 DSL 與使用者看得到的 list 頁決定）裡查找，查不到、運算子
不合法、值不合法、`filter[...]` 的 key 格式不對，一律是 422 `VALIDATION_ERROR`（`unknown_field`、
`invalid_operator`、`invalid_value`），不會變成 500。值全部在 SQLAlchemy 條件裡以參數綁定。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlalchemy as sa
from sqlalchemy.sql import ColumnElement

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.records.directory import escape_like
from jb_one_runtime.records.tables import EntityTable, FieldSpec
from jb_one_runtime.records.validation import (
    DECIMAL_INTEGER_DIGITS,
    INT64_MAX,
    INT64_MIN,
    FieldError,
    InvalidValueError,
    parse_datetime,
    parse_uuid,
    validation_error,
)

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MAX_PAGE = 1_000_000
MAX_SEARCH_LENGTH = 200
MAX_FILTER_VALUES = 100
MAX_FILTER_TEXT = 1000
_FILTER_KEY_RE = re.compile(r"^filter\[([^\[\]]*)\](?:\[([^\[\]]*)\])?$")
_INT_RE = re.compile(r"^-?[0-9]{1,19}$")
_DECIMAL_RE = re.compile(r"^-?[0-9]{1,60}(\.[0-9]{1,60})?$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_RANGE_TYPES = frozenset({"integer", "decimal", "date", "datetime"})
_TEXT_TYPES = frozenset({"string", "text"})
_OPERATORS = frozenset({"gte", "lte", "contains"})
# 不給列表篩選、排序的系統欄位
_HIDDEN = frozenset({"id", "deleted_at"})
_ECHO = 100


@dataclass(frozen=True)
class ListQuery:
    list_page: str | None
    conditions: list[ColumnElement[bool]]
    order_by: list[ColumnElement[Any]]
    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def _visible(page: m.ListPage, role_codes: Collection[str]) -> bool:
    return not page.roles or any(role in role_codes for role in page.roles)


def _fail(field: str, code: str, message: str) -> FieldError:
    return FieldError(field[:_ECHO], code, message)


def _allowed(et: EntityTable, codes: Sequence[str]) -> dict[str, FieldSpec]:
    result: dict[str, FieldSpec] = {}
    for code in codes:
        spec = et.spec(code)
        if spec is None or code in _HIDDEN or (code == "state" and not et.has_state()):
            continue
        result[code] = spec
    return result


def _all_fields(et: EntityTable) -> dict[str, FieldSpec]:
    return _allowed(et, [*et.fields, *et.system])


def find_list_page(
    dsl: ApplicationDsl, et: EntityTable, role_codes: Collection[str], code: str
) -> m.ListPage:
    """`list_page` 必須是使用者看得到、而且實體等於路徑上實體的 list 頁，否則 422。"""
    for page in dsl.pages:
        if (
            isinstance(page, m.ListPage)
            and page.code == code
            and page.entity == et.code
            and _visible(page, role_codes)
        ):
            return page
    raise validation_error([_fail("list_page", "invalid_value", "不是可用的列表頁")])


def _single(items: Sequence[tuple[str, str]], name: str, errors: list[FieldError]) -> str | None:
    values = [value for key, value in items if key == name]
    if len(values) > 1:
        errors.append(_fail(name, "invalid_value", "這個參數只能給一個值"))
        return None
    return values[0] if values else None


def _int_param(
    items: Sequence[tuple[str, str]],
    name: str,
    default: int,
    low: int,
    high: int,
    errors: list[FieldError],
) -> int:
    raw = _single(items, name, errors)
    if raw is None:
        return default
    if not re.fullmatch(r"[0-9]{1,10}", raw) or not low <= int(raw) <= high:
        errors.append(_fail(name, "invalid_value", f"必須是 {low} 到 {high} 的整數"))
        return default
    return int(raw)


def _parse_date(raw: str) -> date:
    if not _DATE_RE.fullmatch(raw):
        raise InvalidValueError("invalid_value", "日期格式必須是 YYYY-MM-DD")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise InvalidValueError("invalid_value", "日期格式必須是 YYYY-MM-DD") from None


def _parse_decimal(raw: str) -> Decimal:
    if not _DECIMAL_RE.fullmatch(raw):
        raise InvalidValueError("invalid_value", "必須是數字")
    try:
        number = Decimal(raw)
    except InvalidOperation:  # 保險：regex 已排除
        raise InvalidValueError("invalid_value", "必須是數字") from None
    if number != 0 and number.adjusted() + 1 > DECIMAL_INTEGER_DIGITS:
        raise InvalidValueError("invalid_value", "數字太大")
    return number


def _parse_value(et: EntityTable, spec: FieldSpec, raw: str) -> Any:
    """篩選值 → 綁定用的 Python 值；不合法丟 `InvalidValueError`（碼一律當 `invalid_value`）。"""
    kind = spec.type
    if "\x00" in raw:
        raise InvalidValueError("invalid_value", "不可包含 NUL 字元")
    if kind in _TEXT_TYPES:
        if len(raw) > MAX_FILTER_TEXT:
            raise InvalidValueError("invalid_value", "文字太長")
        return raw
    if kind == "integer":
        if not _INT_RE.fullmatch(raw) or not INT64_MIN <= int(raw) <= INT64_MAX:
            raise InvalidValueError("invalid_value", "必須是整數")
        return int(raw)
    if kind == "decimal":
        return _parse_decimal(raw)
    if kind == "boolean":
        if raw not in {"true", "false"}:
            raise InvalidValueError("invalid_value", "必須是 true 或 false")
        return raw == "true"
    if kind == "date":
        return _parse_date(raw)
    if kind == "datetime":
        try:
            return parse_datetime(raw)
        except InvalidValueError as exc:
            raise InvalidValueError("invalid_value", exc.message) from None
    if kind == "enum":
        if not isinstance(spec.field, m.EnumField) or raw not in {
            option.value for option in spec.field.options
        }:
            raise InvalidValueError("invalid_value", "不是可選的選項")
        return raw
    if kind == "state":
        if raw not in et.state_codes():
            raise InvalidValueError("invalid_value", "不是有效的狀態代碼")
        return raw
    try:  # reference、user、department
        return parse_uuid(raw)
    except InvalidValueError:
        raise InvalidValueError("invalid_value", "必須是 UUID") from None


def _filter_conditions(
    et: EntityTable,
    items: Sequence[tuple[str, str]],
    allowed: dict[str, FieldSpec],
    errors: list[FieldError],
) -> list[ColumnElement[bool]]:
    # (欄位, 運算子) → 值；保持第一次出現的順序
    grouped: dict[tuple[str, str], list[str]] = {}
    for key, raw in items:
        if not key.startswith("filter["):
            continue
        match = _FILTER_KEY_RE.fullmatch(key)
        if match is None:
            errors.append(_fail(key, "unknown_field", "篩選參數的格式不正確"))
            continue
        field, operator = match.group(1), match.group(2)
        spec = allowed.get(field)
        if spec is None:
            errors.append(_fail(key, "unknown_field", "不能用這個欄位篩選"))
            continue
        if operator is None:
            operator = "eq"
        elif operator not in _OPERATORS or not (
            (operator in {"gte", "lte"} and spec.type in _RANGE_TYPES)
            or (operator == "contains" and spec.type in _TEXT_TYPES)
        ):
            errors.append(_fail(key, "invalid_operator", "這個欄位不支援這個運算子"))
            continue
        grouped.setdefault((field, operator), []).append(raw)

    conditions: list[ColumnElement[bool]] = []
    for (field, operator), raws in grouped.items():
        label = f"filter[{field}]" if operator == "eq" else f"filter[{field}][{operator}]"
        spec = allowed[field]
        if len(raws) > MAX_FILTER_VALUES or (operator != "eq" and len(raws) > 1):
            errors.append(_fail(label, "invalid_value", "給的值太多"))
            continue
        try:
            values = [_parse_value(et, spec, raw) for raw in raws]
        except InvalidValueError as exc:
            errors.append(_fail(label, "invalid_value", exc.message))
            continue
        column = et.col(field)
        if operator == "gte":
            conditions.append(column >= values[0])
        elif operator == "lte":
            conditions.append(column <= values[0])
        elif operator == "contains":
            pattern = "%" + escape_like(values[0]) + "%"
            conditions.append(column.ilike(pattern, escape="\\"))
        elif len(values) == 1:
            conditions.append(column == values[0])
        else:
            conditions.append(column.in_(values))
    return conditions


def _search_condition(et: EntityTable, search_codes: Sequence[str], q: str) -> ColumnElement[bool]:
    pattern = "%" + escape_like(q) + "%"
    parts: list[ColumnElement[bool]] = []
    for code in search_codes:
        spec = et.spec(code)
        if spec is None:
            continue
        column: ColumnElement[Any] = et.col(code)
        if spec.type not in {"string", "text", "enum"}:
            column = sa.cast(column, sa.Text)
        parts.append(column.ilike(pattern, escape="\\"))
    return sa.or_(*parts) if parts else sa.false()


def parse_list_query(
    items: Sequence[tuple[str, str]],
    dsl: ApplicationDsl,
    et: EntityTable,
    role_codes: Collection[str],
) -> ListQuery:
    """把 query string（`(key, value)` 清單）解析成條件、排序與分頁；任何不合法輸入丟 422。"""
    errors: list[FieldError] = []
    page_code = _single(items, "list_page", errors)
    page: m.ListPage | None = None
    if page_code is not None:
        page = find_list_page(dsl, et, role_codes, page_code)

    if page is not None:
        filterable = _allowed(et, page.filters)
        sortable = _allowed(
            et, [*page.columns, *([page.default_sort.field] if page.default_sort else [])]
        )
        search_codes: list[str] = list(page.search_fields)
        default_sort = page.default_sort
        default_size = min(max(page.page_size or DEFAULT_PAGE_SIZE, 1), MAX_PAGE_SIZE)
    else:
        filterable = sortable = _all_fields(et)
        title = et.entity.title_field
        search_codes = [title] if title else []
        default_sort = None
        default_size = DEFAULT_PAGE_SIZE

    conditions = _filter_conditions(et, items, filterable, errors)

    q_raw = _single(items, "q", errors)
    q = q_raw.strip() if q_raw is not None else ""
    if q:
        if len(q) > MAX_SEARCH_LENGTH:
            errors.append(_fail("q", "invalid_value", f"搜尋字串不可超過 {MAX_SEARCH_LENGTH} 個字"))
        elif "\x00" in q:
            errors.append(_fail("q", "invalid_value", "不可包含 NUL 字元"))
        elif not search_codes:
            errors.append(_fail("q", "invalid_value", "這個列表沒有可搜尋的欄位"))
        else:
            conditions.append(_search_condition(et, search_codes, q))

    sort_field = default_sort.field if default_sort else "created_at"
    descending = default_sort.direction == "desc" if default_sort else True
    sort_raw = _single(items, "sort", errors)
    if sort_raw is not None:
        name = sort_raw[1:] if sort_raw.startswith("-") else sort_raw
        if name in sortable:
            sort_field, descending = name, sort_raw.startswith("-")
        else:
            errors.append(_fail("sort", "unknown_field", "不能用這個欄位排序"))

    page_number = _int_param(items, "page", 1, 1, MAX_PAGE, errors)
    page_size = _int_param(items, "page_size", default_size, 1, MAX_PAGE_SIZE, errors)
    if errors:
        raise validation_error(errors)

    sort_column = et.col(sort_field)
    order_by: list[ColumnElement[Any]] = [
        sort_column.desc() if descending else sort_column.asc(),
        et.col("id").asc(),
    ]
    return ListQuery(page_code, conditions, order_by, page_number, page_size)
