"""報告期間的計算：以當地（`BACKUP_TIMEZONE`）午夜切，存成 UTC 的 timestamptz；結束時間不含。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

MAX_PERIOD_DAYS = 366


class PeriodError(ValueError):
    """指定的期間不合法；訊息可直接顯示給使用者。"""


@dataclass(frozen=True)
class Period:
    period_type: str  # weekly | monthly
    start: datetime  # UTC，含
    end: datetime  # UTC，不含


def _midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(UTC)


def previous_week(now: datetime, tz: ZoneInfo) -> Period:
    """上一個完整的週（週一 00:00 ～ 下週一 00:00）。"""
    today = now.astimezone(tz).date()
    this_monday = today - timedelta(days=today.weekday())
    return Period(
        "weekly", _midnight(this_monday - timedelta(days=7), tz), _midnight(this_monday, tz)
    )


def previous_month(now: datetime, tz: ZoneInfo) -> Period:
    """上一個完整的月（1 日 00:00 ～ 下月 1 日 00:00）。"""
    today = now.astimezone(tz).date()
    first = today.replace(day=1)
    last_of_previous = first - timedelta(days=1)
    return Period("monthly", _midnight(last_of_previous.replace(day=1), tz), _midnight(first, tz))


def custom_period(
    period_type: str, start_day: date, end_day: date | None, *, now: datetime, tz: ZoneInfo
) -> Period:
    """手動指定：`start_day`、`end_day` 都是當地日期且都含；沒給 `end_day` 時依類型推算
    （weekly＝起日起 7 天；monthly＝起日所在月的月底）。"""
    if end_day is None:
        if period_type == "weekly":
            end_day = start_day + timedelta(days=6)
        else:
            next_first = (start_day.replace(day=1) + timedelta(days=32)).replace(day=1)
            end_day = next_first - timedelta(days=1)
    if end_day < start_day:
        raise PeriodError("結束日期不可早於起始日期")
    if (end_day - start_day).days + 1 > MAX_PERIOD_DAYS:
        raise PeriodError(f"期間最長 {MAX_PERIOD_DAYS} 天")
    if start_day > now.astimezone(tz).date():
        raise PeriodError("起始日期不可是未來")
    return Period(period_type, _midnight(start_day, tz), _midnight(end_day + timedelta(days=1), tz))


def title_of(period: Period, tz: ZoneInfo) -> str:
    start = period.start.astimezone(tz)
    last = (period.end.astimezone(tz) - timedelta(seconds=1)).date()
    kind = "維運週報" if period.period_type == "weekly" else "維運月報"
    if (
        period.period_type == "monthly"
        and start.day == 1
        and (last + timedelta(days=1)).day == 1
        and last.month == start.month
    ):
        return f"{kind} {start.year} 年 {start.month} 月"
    return f"{kind} {start.date().isoformat()} ～ {last.isoformat()}"
