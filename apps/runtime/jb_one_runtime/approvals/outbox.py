"""outbox：簽核引擎在**同一個交易**裡寫入的事件，之後由發送程序轉給 n8n（ADR-0011）。

n8n 失效不影響簽核本身：事件只是寫一列，`published_at` 為 null 表示還沒送出。

事件型別：

| `event_type` | 什麼時候 |
|---|---|
| `record.transitioned` | 執行沒有簽核步驟的 transition（例如指派、開始處理、更新進度） |
| `record.submitted` | 執行有簽核步驟的 transition（送簽） |
| `approval.approved` | 某位核准人核准（`step_completed` 表示這一關是否因此完成） |
| `approval.rejected` | 某位核准人退回（`step_rejected`：這一關是否因此退回、單回到 `reject_to`） |
| `approval.completed` | 一張單的所有步驟都完成，記錄進入 transition 的 `to` |
| `record.closed` | 記錄進入 `final: true` 的狀態 |

payload 只放識別資訊與狀態：不放姓名、email 等個資；`title` 是記錄的 `title_field` 欄位值
（欄位值本來就是應用資料）。使用者以 id 表示，n8n 要寄信時再向平台查。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_runtime.approvals.tables import outbox_table
from jb_one_runtime.contracts import TargetEnvironment
from jb_one_runtime.db import AppTarget


def _ids(values: Iterable[uuid.UUID]) -> list[str]:
    return sorted({str(value) for value in values})


def event_payload(
    *,
    app_code: str,
    environment: TargetEnvironment,
    entity: str,
    record_id: uuid.UUID,
    title: Any,
    transition: str,
    from_state: str | None,
    to_state: str | None,
    actor_id: uuid.UUID,
    occurred_at: datetime,
    instance_id: uuid.UUID | None = None,
    step: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "app": app_code,
        "environment": environment,
        "entity": entity,
        "record_id": str(record_id),
        "title": title
        if isinstance(title, str | int | float | bool) or title is None
        else str(title),
        "transition": transition,
        "from_state": from_state,
        "to_state": to_state,
        "actor_id": str(actor_id),
        "occurred_at": occurred_at.isoformat(),
        "instance_id": str(instance_id) if instance_id is not None else None,
        "step": step,
    }
    for key, value in extra.items():
        if isinstance(value, set | frozenset | list | tuple) and all(
            isinstance(item, uuid.UUID) for item in value
        ):
            payload[key] = _ids(value)
        else:
            payload[key] = value
    return payload


async def emit(
    conn: AsyncConnection, target: AppTarget, events: Iterable[tuple[str, dict[str, Any]]]
) -> None:
    rows = [{"event_type": kind, "payload": payload} for kind, payload in events]
    if rows:
        await conn.execute(sa.insert(outbox_table(target)), rows)
