"""報表的執行參數：日期區間（`from`／`to` 或 `range`）、部門、分頁。

- 日期一律是 `YYYY-MM-DD`、**含頭含尾**，以 **Asia/Taipei** 的日曆解讀：datetime 欄位換算成
  `[from 00:00, to+1 00:00)` 的 UTC 區間。只給一邊是開放區間。
- `range` 是關鍵字（`today`、`this_week`（週一起）、`this_month`、`this_year`、`last_7_days`、
  `last_30_days`（含今天）、`last_week`、`last_month`、`last_year`），或 `all`（不限日期，
  用來覆蓋 DSL 的 `default_range`）。`range` 不能和 `from`／`to` 一起給。
- 三者都沒給時用 DSL 的 `parameters.default_range`（有的話）。
- 報表沒有 `date_field` 卻帶了日期參數、沒有 `department_field` 卻帶了 `department_id`：422。
- `department_id` 必須是存在的部門；篩選包含它的所有下層部門。

不合法的輸入一律 422 `VALIDATION_ERROR`（`details[].field` 是參數名稱）。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.records.conditions import within_window
from jb_one_runtime.records.validation import APP_TIMEZONE, FieldError, validation_error

DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
MAX_PAGE = 100_000
ALL_RANGE = "all"
RANGES = (
    "today",
    "this_week",
    "this_month",
    "this_year",
    "last_7_days",
    "last_30_days",
    "last_week",
    "last_month",
    "last_year",
)
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_PAGE_RE = re.compile(r"^[0-9]{1,7}$")


@dataclass(frozen=True)
class ReportParams:
    """解析後的參數。`date_from`／`date_to` 含頭含尾（已套用 range 或 default_range）。"""

    date_from: date | None = None
    date_to: date | None = None
    range: str | None = None
    department_id: uuid.UUID | None = None
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def range_window(keyword: str, now: datetime) -> tuple[date, date]:
    """關鍵字 → （起日, 迄日），含頭含尾。`keyword` 必須在 `RANGES` 裡。"""
    today = now.astimezone(APP_TIMEZONE).date()
    if keyword == "last_week":
        start = today - timedelta(days=today.weekday() + 7)
        return start, start + timedelta(days=6)
    if keyword == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if keyword == "last_year":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    window = within_window(keyword, now)
    if window is None:  # 保險：呼叫端已檢查
        raise ValueError(f"unknown range {keyword!r}")
    return window.start_date, window.end_date - timedelta(days=1)


def _single(items: list[tuple[str, str]], name: str, errors: list[FieldError]) -> str | None:
    values = [value for key, value in items if key == name]
    if len(values) > 1:
        errors.append(FieldError(name, "invalid_value", "這個參數只能給一個值"))
        return None
    if not values:
        return None
    value = values[0].strip()
    return value or None


def _date(raw: str | None, name: str, errors: list[FieldError]) -> date | None:
    if raw is None:
        return None
    if not _DATE_RE.fullmatch(raw):
        errors.append(FieldError(name, "invalid_value", "日期格式必須是 YYYY-MM-DD"))
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        errors.append(FieldError(name, "invalid_value", "日期格式必須是 YYYY-MM-DD"))
        return None


def _int(raw: str | None, name: str, default: int, high: int, errors: list[FieldError]) -> int:
    if raw is None:
        return default
    if not _PAGE_RE.fullmatch(raw) or not 1 <= int(raw) <= high:
        errors.append(FieldError(name, "invalid_value", f"必須是 1 到 {high} 的整數"))
        return default
    return int(raw)


def parse_report_params(
    items: list[tuple[str, str]] | Mapping[str, str | None],
    report: m.Report,
    now: datetime,
    *,
    paged: bool = True,
) -> ReportParams:
    """query string（或內部介面的 body）→ `ReportParams`；部門是否存在由呼叫端再查。"""
    pairs = (
        [(key, value) for key, value in items.items() if value is not None]
        if isinstance(items, Mapping)
        else list(items)
    )
    errors: list[FieldError] = []
    params = report.parameters or m.ReportParameters()
    raw_from = _single(pairs, "from", errors)
    raw_to = _single(pairs, "to", errors)
    raw_range = _single(pairs, "range", errors)
    raw_department = _single(pairs, "department_id", errors)

    date_from = _date(raw_from, "from", errors)
    date_to = _date(raw_to, "to", errors)
    keyword: str | None = None
    if params.date_field is None:
        for name, raw in (("from", raw_from), ("to", raw_to), ("range", raw_range)):
            if raw is not None:
                errors.append(FieldError(name, "unknown_field", "這份報表沒有日期區間參數"))
    elif raw_range is not None:
        if raw_from is not None or raw_to is not None:
            errors.append(FieldError("range", "invalid_value", "range 不能和 from／to 一起使用"))
        elif raw_range != ALL_RANGE and raw_range not in RANGES:
            errors.append(
                FieldError(
                    "range",
                    "invalid_value",
                    f"range 必須是 {'、'.join((*RANGES, ALL_RANGE))} 其中之一",
                )
            )
        else:
            keyword = raw_range
    elif raw_from is None and raw_to is None and params.default_range is not None:
        keyword = params.default_range
    if keyword is not None and keyword != ALL_RANGE:
        date_from, date_to = range_window(keyword, now)
    if date_from is not None and date_to is not None and date_from > date_to:
        errors.append(FieldError("from", "invalid_value", "起日不能晚於迄日"))

    department_id: uuid.UUID | None = None
    if raw_department is not None:
        if params.department_field is None:
            errors.append(FieldError("department_id", "unknown_field", "這份報表沒有部門參數"))
        else:
            try:
                department_id = uuid.UUID(raw_department)
            except ValueError:
                errors.append(FieldError("department_id", "invalid_value", "必須是 UUID"))

    page = page_size = 0
    if paged:
        page = _int(_single(pairs, "page", errors), "page", 1, MAX_PAGE, errors)
        page_size = _int(
            _single(pairs, "page_size", errors),
            "page_size",
            DEFAULT_PAGE_SIZE,
            MAX_PAGE_SIZE,
            errors,
        )
    if errors:
        raise validation_error(errors)
    return ReportParams(
        date_from=date_from,
        date_to=date_to,
        range=keyword,
        department_id=department_id,
        page=page or 1,
        page_size=page_size or DEFAULT_PAGE_SIZE,
    )
