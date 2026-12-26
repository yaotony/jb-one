"""寫入時的欄位驗證（純函式，不碰資料庫）。

輸入是 JSON body（已解析成 Python 物件），輸出是轉成 Python 型別（`Decimal`、`date`、`datetime`、
`uuid.UUID`…）、可以直接綁定到 SQL 的值，以及逐欄的 `FieldError`。

- `""` 一律視為 null（前端的空輸入）；string／text 不做 trim。
- POST：key 完全沒出現才套用 `default`（有出現但是 null 不套用）；PATCH 只驗證有帶的欄位。
- 系統欄位與 `state` 不可以由 body 帶（`not_allowed`），DSL 沒宣告的欄位是 `unknown_field`。
- `pattern` 用 `re.search`（錨點要自己寫在 pattern 裡），而且在長度檢查通過之後才比對。
"""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.ddl.types import DEFAULT_STRING_LENGTH
from jb_one_runtime.errors import ErrorCode, RuntimeAppError
from jb_one_runtime.records.tables import PROTECTED_FIELDS

APP_TIMEZONE = ZoneInfo("Asia/Taipei")
DEFAULT_DECIMAL_SCALE = 2
DECIMAL_INTEGER_DIGITS = 18  # numeric(24,6)
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
MAX_FIELD_NAME_ECHO = 100
_MAX_DECIMAL_TEXT = 60
_DECIMAL_RE = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_RECORD_FIELD = "_record"


@dataclass(frozen=True)
class FieldError:
    field: str
    code: str
    message: str

    def as_detail(self) -> dict[str, str]:
        return {"field": self.field, "code": self.code, "message": self.message}


@dataclass(frozen=True)
class DefaultContext:
    """套用預設值所需的環境（`now` 為 UTC、`today` 為 Asia/Taipei 的日期，D10）。"""

    user_id: uuid.UUID
    department_id: uuid.UUID | None
    now: datetime
    today: date


def default_context(user_id: uuid.UUID, department_id: uuid.UUID | None) -> DefaultContext:
    now = datetime.now(UTC)
    return DefaultContext(user_id, department_id, now, now.astimezone(APP_TIMEZONE).date())


def validation_error(errors: list[FieldError]) -> RuntimeAppError:
    return RuntimeAppError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "資料驗證失敗",
        [error.as_detail() for error in errors],
    )


class InvalidValueError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _echo(key: str) -> str:
    return key[:MAX_FIELD_NAME_ECHO]


def _length_check(value: str, min_length: int | None, max_length: int | None) -> None:
    if min_length is not None and len(value) < min_length:
        raise InvalidValueError("too_short", f"長度不可少於 {min_length} 個字")
    if max_length is not None and len(value) > max_length:
        raise InvalidValueError("too_long", f"長度不可超過 {max_length} 個字")


def _coerce_string(field: m.StringField | m.TextField, value: Any) -> str:
    if not isinstance(value, str):
        raise InvalidValueError("invalid_type", "必須是文字")
    if "\x00" in value:
        raise InvalidValueError("invalid_type", "不可包含 NUL 字元")
    max_length = field.max_length
    if max_length is None and isinstance(field, m.StringField):
        max_length = DEFAULT_STRING_LENGTH
    _length_check(value, field.min_length, max_length)
    if isinstance(field, m.StringField) and field.pattern is not None:
        # ReDoS 防護：比對的字串長度一定先被 max_length（沒寫時 255，DSL 上限 10000）擋住；
        # pattern 本身的巢狀量詞與長度由 DSL 的引用檢查擋下（`jb_one_dsl` 的 `pattern_problem`）。
        if len(value) > (max_length or DEFAULT_STRING_LENGTH):  # 保險：上面已檢查過
            raise InvalidValueError("too_long", f"長度不可超過 {max_length} 個字")
        try:
            matched = re.search(field.pattern, value) is not None
        except re.error:  # DSL 驗證已檢查過，這裡只是保險
            matched = False
        if not matched:
            raise InvalidValueError("pattern", "格式不符")
    return value


def _coerce_integer(field: m.IntegerField, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidValueError("invalid_type", "必須是整數")
    low = INT64_MIN if field.min is None else max(field.min, INT64_MIN)
    high = INT64_MAX if field.max is None else min(field.max, INT64_MAX)
    if value < low or value > high:
        if field.min is not None and value < field.min:
            raise InvalidValueError("out_of_range", f"不可小於 {field.min}")
        if field.max is not None and value > field.max:
            raise InvalidValueError("out_of_range", f"不可大於 {field.max}")
        raise InvalidValueError("out_of_range", "數值超出範圍")
    return value


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise InvalidValueError("invalid_type", "必須是數字")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidValueError("invalid_type", "必須是有限的數字")
        return Decimal(repr(value))
    if isinstance(value, str):
        if len(value) > _MAX_DECIMAL_TEXT or not _DECIMAL_RE.fullmatch(value):
            raise InvalidValueError("invalid_type", "必須是數字")
        try:
            return Decimal(value)
        except InvalidOperation:  # 保險：regex 已排除
            raise InvalidValueError("invalid_type", "必須是數字") from None
    raise InvalidValueError("invalid_type", "必須是數字")


def _coerce_decimal(field: m.DecimalField, value: Any) -> Decimal:
    number = _to_decimal(value)
    normalized = number.normalize()
    exponent = int(normalized.as_tuple().exponent)  # 有限數字，exponent 一定是 int
    if number != 0 and normalized.adjusted() + 1 > DECIMAL_INTEGER_DIGITS:
        raise InvalidValueError("out_of_range", f"整數部分不可超過 {DECIMAL_INTEGER_DIGITS} 位")
    scale = DEFAULT_DECIMAL_SCALE if field.scale is None else field.scale
    if -exponent > scale:
        raise InvalidValueError("scale", f"小數位數不可超過 {scale} 位")
    if field.min is not None and number < Decimal(str(field.min)):
        raise InvalidValueError("out_of_range", f"不可小於 {field.min}")
    if field.max is not None and number > Decimal(str(field.max)):
        raise InvalidValueError("out_of_range", f"不可大於 {field.max}")
    return number


def _coerce_date(value: Any) -> date:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise InvalidValueError("invalid_type", "日期格式必須是 YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise InvalidValueError("invalid_type", "日期格式必須是 YYYY-MM-DD") from None


def parse_datetime(value: Any) -> datetime:
    """ISO 8601 且必須帶時區（offset 或 `Z`）；轉成 UTC。"""
    if not isinstance(value, str) or len(value) > 64:
        raise InvalidValueError("invalid_type", "時間格式必須是帶時區的 ISO 8601")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise InvalidValueError("invalid_type", "時間格式必須是帶時區的 ISO 8601") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise InvalidValueError("invalid_type", "時間必須包含時區（例如 +08:00 或 Z）")
    try:
        return parsed.astimezone(UTC)
    except (OverflowError, ValueError):
        raise InvalidValueError("invalid_type", "時間超出範圍") from None


def parse_uuid(value: Any) -> uuid.UUID:
    if not isinstance(value, str):
        raise InvalidValueError("invalid_type", "必須是 UUID")
    try:
        return uuid.UUID(value)
    except ValueError:
        raise InvalidValueError("invalid_type", "必須是 UUID") from None


def _coerce(field: m.EntityField, value: Any) -> Any:
    if isinstance(field, m.StringField | m.TextField):
        return _coerce_string(field, value)
    if isinstance(field, m.IntegerField):
        return _coerce_integer(field, value)
    if isinstance(field, m.DecimalField):
        return _coerce_decimal(field, value)
    if isinstance(field, m.BooleanField):
        if not isinstance(value, bool):
            raise InvalidValueError("invalid_type", "必須是 true 或 false")
        return value
    if isinstance(field, m.DateField):
        return _coerce_date(value)
    if isinstance(field, m.DatetimeField):
        return parse_datetime(value)
    if isinstance(field, m.EnumField):
        if not isinstance(value, str):
            raise InvalidValueError("invalid_type", "必須是文字")
        if value not in {option.value for option in field.options}:
            raise InvalidValueError("invalid_option", "不是可選的選項")
        return value
    return parse_uuid(value)  # reference、user、department


def _default_raw(source: m.ValueSource, ctx: DefaultContext) -> Any:
    if isinstance(source, m.LiteralValue):
        return source.literal
    match source.from_:
        case "current_user":
            return str(ctx.user_id)
        case "current_user_department":
            return str(ctx.department_id) if ctx.department_id else None
        case "now":
            return ctx.now.isoformat()
        case "today":
            return ctx.today.isoformat()
    return None  # pragma: no cover - Literal 已窮舉


def source_value(source: m.ValueSource, ctx: DefaultContext) -> Any:
    """ValueSource（`literal` 或 `from`）在執行當下的原始值（JSON 形式，之後再經欄位驗證）。"""
    return _default_raw(source, ctx)


def _is_empty(value: Any) -> bool:
    return value is None or value == ""


def _check_keys(
    entity: m.Entity, body: dict[str, Any], errors: list[FieldError]
) -> dict[str, m.EntityField]:
    declared = {field.code: field for field in entity.fields}
    for key in body:
        if key in PROTECTED_FIELDS:
            errors.append(FieldError(_echo(key), "not_allowed", "這個欄位由系統管理，不可以修改"))
        elif key not in declared:
            errors.append(FieldError(_echo(key), "unknown_field", "沒有這個欄位"))
    return declared


def _require_object(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise validation_error(
            [FieldError(_RECORD_FIELD, "invalid_type", "請求內容必須是 JSON 物件")]
        )
    return body


def validate_create(
    entity: m.Entity, body: Any, ctx: DefaultContext
) -> tuple[dict[str, Any], list[FieldError]]:
    """POST：回傳（所有自訂欄位的值，沒有值為 None；錯誤清單）。"""
    data = _require_object(body)
    errors: list[FieldError] = []
    declared = _check_keys(entity, data, errors)
    values: dict[str, Any] = {}
    for code, field in declared.items():
        if code in data:
            raw = data[code]
        elif field.default is not None:
            raw = _default_raw(field.default, ctx)  # key 完全沒出現才套用預設值
        else:
            raw = None
        if _is_empty(raw):
            values[code] = None
            if field.required:
                errors.append(FieldError(code, "required", "這個欄位必填"))
            continue
        try:
            values[code] = _coerce(field, raw)
        except InvalidValueError as exc:
            values[code] = None
            errors.append(FieldError(code, exc.code, exc.message))
    return values, errors


def validate_update(entity: m.Entity, body: Any) -> tuple[dict[str, Any], list[FieldError]]:
    """PATCH：只驗證有帶的欄位；回傳（有帶的欄位 → 新值，錯誤清單）。"""
    data = _require_object(body)
    errors: list[FieldError] = []
    declared = _check_keys(entity, data, errors)
    values: dict[str, Any] = {}
    for code, field in declared.items():
        if code not in data:
            continue
        raw = data[code]
        if _is_empty(raw):
            values[code] = None
            if field.required:
                errors.append(FieldError(code, "required", "這個欄位必填"))
            continue
        try:
            values[code] = _coerce(field, raw)
        except InvalidValueError as exc:
            errors.append(FieldError(code, exc.code, exc.message))
    return values, errors


def unique_groups(entity: m.Entity) -> list[tuple[str, ...]]:
    """唯一性群組：欄位 `unique: true`（單欄位）與 `indexes[].unique`（組合）；去重並保持順序。"""
    groups: list[tuple[str, ...]] = [(f.code,) for f in entity.fields if f.unique]
    groups += [tuple(index.fields) for index in entity.indexes if index.unique]
    seen: set[tuple[str, ...]] = set()
    unique: list[tuple[str, ...]] = []
    for group in groups:
        if group not in seen:
            seen.add(group)
            unique.append(group)
    return unique
