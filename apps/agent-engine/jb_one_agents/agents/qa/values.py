"""依欄位宣告產生合法與不合法的值（純函式，P5-b1 #75）。

合法值依 `docs/APPLICATION_DSL.md` 的欄位型別與驗證規則推導：長度、上下限、選項、`pattern`
（用 `re` 的剖析器從 pattern 產生一個最短的符合字串，產生不出來就視為無法自動產生）。
`serial` 讓每一筆記錄的字串值都不同（`unique` 欄位不會撞值）。

產生的值有三種佔位字串，由執行器在執行當下換成實際的 id：`$user:<key>`、`$dept:<key>`、
`$<變數>`（之前步驟存下的記錄 id）。
"""

from __future__ import annotations

import re

# `re` 的剖析器（標準函式庫內部模組，沒有型別 stub）：只用來把 pattern 拆成 token
import re._constants as sre_constants  # type: ignore[import-not-found]
import re._parser as sre_parse  # type: ignore[import-not-found]
from typing import Any

from jb_one_dsl.v1_0 import models as m

DEFAULT_STRING_MAX = 255
NIL_UUID = "00000000-0000-0000-0000-000000000000"
SAMPLE_DATE = "2027-01-15"
SAMPLE_DATETIME = "2027-01-15T08:00:00+08:00"
_INT64_MAX = 2**63 - 1
_MAX_PATTERN_OUTPUT = 400


class UnbuildableError(Exception):
    """這個值（或這個案例需要的資料）無法依 DSL 自動產生；案例會標成 skipped 並附上原因。"""


def user_ref(key: str) -> str:
    return f"$user:{key}"


def dept_ref(key: str) -> str:
    return f"$dept:{key}"


def var_ref(name: str) -> str:
    return f"${name}"


# ---- pattern → 最短的符合字串 ----


def _category_char(category: Any) -> str:
    if category == sre_constants.CATEGORY_DIGIT:
        return "1"
    if category == sre_constants.CATEGORY_SPACE:
        return " "
    if category == sre_constants.CATEGORY_WORD:
        return "a"
    if category == sre_constants.CATEGORY_NOT_DIGIT:
        return "a"
    if category == sre_constants.CATEGORY_NOT_SPACE:
        return "a"
    if category == sre_constants.CATEGORY_NOT_WORD:
        return "-"
    raise UnbuildableError("pattern 用到不支援的字元類別")


def _in_char(items: list[tuple[Any, Any]]) -> str:
    if items and items[0][0] == sre_constants.NEGATE:
        # 否定字元集：從常見字元裡挑一個不在集合內的
        for candidate in "aA1-_x":
            if re.fullmatch(_rebuild_in(items), candidate):
                return candidate
        raise UnbuildableError("pattern 的否定字元集無法產生值")
    for op, arg in items:
        if op == sre_constants.LITERAL:
            return chr(arg)
        if op == sre_constants.RANGE:
            return chr(arg[0])
        if op == sre_constants.CATEGORY:
            return _category_char(arg)
    raise UnbuildableError("pattern 的字元集無法產生值")


def _rebuild_in(items: list[tuple[Any, Any]]) -> str:
    """把（否定）字元集組回 regex，只給 `_in_char` 驗證候選字元。"""
    parts: list[str] = []
    negate = False
    for op, arg in items:
        if op == sre_constants.NEGATE:
            negate = True
        elif op == sre_constants.LITERAL:
            parts.append(re.escape(chr(arg)))
        elif op == sre_constants.RANGE:
            parts.append(f"{re.escape(chr(arg[0]))}-{re.escape(chr(arg[1]))}")
        elif op == sre_constants.CATEGORY:
            parts.append(
                {
                    sre_constants.CATEGORY_DIGIT: r"\d",
                    sre_constants.CATEGORY_NOT_DIGIT: r"\D",
                    sre_constants.CATEGORY_SPACE: r"\s",
                    sre_constants.CATEGORY_NOT_SPACE: r"\S",
                    sre_constants.CATEGORY_WORD: r"\w",
                    sre_constants.CATEGORY_NOT_WORD: r"\W",
                }.get(arg, "")
            )
    return "[" + ("^" if negate else "") + "".join(parts) + "]"


def _emit(tokens: Any, depth: int = 0) -> str:
    if depth > 20:
        raise UnbuildableError("pattern 太複雜")
    out: list[str] = []
    for op, arg in tokens:
        if op == sre_constants.LITERAL:
            out.append(chr(arg))
        elif op == sre_constants.NOT_LITERAL:
            out.append("a" if chr(arg) != "a" else "b")
        elif op == sre_constants.ANY:
            out.append("a")
        elif op == sre_constants.IN:
            out.append(_in_char(arg))
        elif op in (
            sre_constants.MAX_REPEAT,
            sre_constants.MIN_REPEAT,
            sre_constants.POSSESSIVE_REPEAT,
        ):
            low, _high, sub = arg
            out.append(_emit(sub, depth + 1) * int(low))
        elif op == sre_constants.SUBPATTERN:
            out.append(_emit(arg[-1], depth + 1))
        elif op == sre_constants.ATOMIC_GROUP:
            out.append(_emit(arg, depth + 1))
        elif op == sre_constants.BRANCH:
            out.append(_emit(arg[1][0], depth + 1))
        elif op == sre_constants.AT:
            continue
        elif op == sre_constants.CATEGORY:
            out.append(_category_char(arg))
        else:
            raise UnbuildableError("pattern 用到不支援的語法")
        if sum(len(part) for part in out) > _MAX_PATTERN_OUTPUT:
            raise UnbuildableError("pattern 需要的字串太長")
    return "".join(out)


def sample_for_pattern(pattern: str) -> str:
    """產生一個 `re.search(pattern, 值)` 成立的最短字串；產生不出來丟 `UnbuildableError`。"""
    try:
        parsed = sre_parse.parse(pattern)
    except re.error:
        raise UnbuildableError("pattern 無法剖析") from None
    value = _emit(parsed)
    if re.search(pattern, value) is None:
        raise UnbuildableError("無法自動產生符合 pattern 的值")
    return value


def unique_variant(pattern: str, base: str, serial: int) -> str:
    """把 `serial` 編進符合 pattern 的字串（先換數字位，再換小寫字母位），讓 unique 欄位不撞值。

    換了之後不符合 pattern 就退回原本的字串。
    """
    run = re.search(r"[0-9]+", base)
    if run is not None:
        text = str(serial).rjust(len(run.group()), "0")
        candidate = base[: run.start()] + text + base[run.end() :]
        if re.search(pattern, candidate):
            return candidate
    chars = list(base)
    digits = [i for i, c in enumerate(chars) if c.isdigit()]
    if digits:
        text = str(serial).rjust(len(digits), "0")[-len(digits) :]
        for position, digit in zip(digits, text, strict=True):
            chars[position] = digit
        candidate = "".join(chars)
        if re.search(pattern, candidate):
            return candidate
    chars = list(base)
    letters = [i for i, c in enumerate(chars) if "a" <= c <= "z"]
    if letters:
        value = serial
        for position in reversed(letters):
            chars[position] = chr(ord("a") + value % 26)
            value //= 26
        candidate = "".join(chars)
        if re.search(pattern, candidate):
            return candidate
    return base


# ---- 合法值 ----


def _fit_length(base: str, min_length: int | None, max_length: int) -> str:
    value = base
    if min_length is not None and len(value) < min_length:
        value = value + "x" * (min_length - len(value))
    return value[:max_length]


def _number(low: float | None, high: float | None, offset: int = 0) -> int:
    start = int(low) if low is not None and float(low).is_integer() else None
    if low is not None and start is None:
        start = int(low) + 1
    if start is None:
        start = 0 if high is None or high >= 0 else int(high)
    value = start + offset
    if high is not None and value > high:
        value = start
    return value


def valid_value(
    field: Any,
    serial: int,
    *,
    actor_department: str,
    user_value: str,
    unique: bool = False,
) -> Any:
    """自訂欄位的一個合法值；reference 由呼叫端處理（要先建被參照的記錄）。

    `unique`：欄位本身 `unique: true` 或在唯一索引裡，值要隨 `serial` 變化。
    """
    unique = unique or bool(getattr(field, "unique", False))
    if isinstance(field, m.StringField):
        max_length = field.max_length or DEFAULT_STRING_MAX
        if field.pattern:
            value = sample_for_pattern(field.pattern)
            if unique:
                value = unique_variant(field.pattern, value, serial)
            if len(value) > max_length or (field.min_length and len(value) < field.min_length):
                raise UnbuildableError(f"「{field.name}」無法同時符合 pattern 與長度限制")
            return value
        return _fit_length(f"QA{serial}", field.min_length, max_length)
    if isinstance(field, m.TextField):
        max_length = field.max_length or 10_000
        return _fit_length(f"QA 自動測試 {serial}", field.min_length, max_length)
    if isinstance(field, m.IntegerField):
        return _number(field.min, field.max, serial if unique else 0)
    if isinstance(field, m.DecimalField):
        return _number(field.min, field.max, serial if unique else 0)
    if isinstance(field, m.BooleanField):
        return True
    if isinstance(field, m.DateField):
        return SAMPLE_DATE
    if isinstance(field, m.DatetimeField):
        return SAMPLE_DATETIME
    if isinstance(field, m.EnumField):
        return field.options[0].value
    if isinstance(field, m.UserField):
        return user_ref(user_value)
    if isinstance(field, m.DepartmentField):
        return dept_ref(actor_department)
    raise UnbuildableError(f"「{field.name}」的型別無法自動產生值")


def changed_value(field: Any, current: Any, serial: int) -> Any | None:
    """修改用的另一個合法值；這個欄位不適合拿來測修改時回 None。"""
    if isinstance(field, m.StringField) and not field.pattern:
        max_length = field.max_length or DEFAULT_STRING_MAX
        value = _fit_length(f"QA{serial}U", field.min_length, max_length)
        return None if value == current else value
    if isinstance(field, m.TextField):
        max_length = field.max_length or 10_000
        value = _fit_length(f"QA 自動測試修改 {serial}", field.min_length, max_length)
        return None if value == current else value
    if isinstance(field, m.IntegerField):
        number = _number(field.min, field.max, 1)
        return None if number == current else number
    if isinstance(field, m.BooleanField):
        return False
    if isinstance(field, m.EnumField) and len(field.options) > 1:
        return field.options[1].value
    return None


# ---- 不合法值（預期的錯誤代碼依 APPLICATION_DSL.md「寫入時的驗證」） ----


def invalid_value(field: Any) -> tuple[Any, str] | None:
    """（不合法的值, 預期的 details[].code）；這個欄位沒有適合的格式錯誤時回 None。"""
    if isinstance(field, m.StringField):
        if field.max_length is not None and field.max_length >= 10_000:
            return None
        return "x" * ((field.max_length or DEFAULT_STRING_MAX) + 1), "too_long"
    if isinstance(field, m.TextField):
        if field.max_length is None or field.max_length >= 10_000:
            return None
        return "x" * (field.max_length + 1), "too_long"
    if isinstance(field, m.IntegerField):
        return "abc", "invalid_type"
    if isinstance(field, m.DecimalField):
        return "abc", "invalid_type"
    if isinstance(field, m.BooleanField):
        return "yes", "invalid_type"
    if isinstance(field, m.DateField):
        return "2027-13-45", "invalid_type"
    if isinstance(field, m.DatetimeField):
        return "2027-01-15T08:00:00", "invalid_type"
    if isinstance(field, m.EnumField):
        return "qa_invalid_option", "invalid_option"
    if isinstance(field, m.UserField):
        return NIL_UUID, "user_inactive"
    if isinstance(field, m.DepartmentField):
        return NIL_UUID, "department_not_found"
    if isinstance(field, m.ReferenceField):
        return NIL_UUID, "reference_not_found"
    return None


def comparable(field: Any) -> bool:
    """回應的值可以和送出的值直接比對（decimal、datetime 的輸出格式不同，不比）。"""
    return not isinstance(field, m.DecimalField | m.DatetimeField | m.ReferenceField)


def within_int64(value: int) -> bool:
    return -_INT64_MAX - 1 <= value <= _INT64_MAX
