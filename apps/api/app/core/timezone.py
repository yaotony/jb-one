"""平台的日期邊界用台灣時間（UTC+8，沒有日光節約）；固定位移，不依賴系統的 tzdata。"""

from __future__ import annotations

from datetime import timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
