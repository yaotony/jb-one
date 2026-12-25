"""白名單動作 `purge_expired_queue`：清除 Celery 佇列裡已過期的訊息。

- 目標：佇列名稱，只能是 `OPS_REMEDIATION_QUEUES` 列的（預設 agents、ops）。
- 「過期」：訊息 headers 的 `expires` 已經過了（Celery 對這種訊息只會丟棄，留著只會塞住佇列、
  讓佇列長度告警一直響）。沒有 `expires` 的訊息一律不動。
- 前置檢查：佇列在允許清單、Redis 可用、確實有過期訊息（沒有就不需要做）。
- 執行：逐筆 `LREM` 掉過期訊息（只刪完全相同的那一筆，不影響其他訊息）。
- 驗證：重新掃描，過期訊息為 0。
- 一次最多掃 `SCAN_LIMIT` 筆（大佇列分次處理，驗證會照實回報還剩多少）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from app.models import Incident
from app.services.alert_rule_catalog import QUEUE_BACKLOG
from app.services.remediation.base import (
    ActionContext,
    CheckResult,
    ExecutionResult,
    VerificationResult,
)
from app.services.remediation.base import RemediationAction as Action

CODE = "purge_expired_queue"
SCAN_LIMIT = 10_000


def _expires(raw: str) -> datetime | None:
    try:
        message: Any = json.loads(raw)
        value = (message.get("headers") or {}).get("expires")
    except (ValueError, AttributeError, TypeError):
        return None
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def _expired(ctx: ActionContext) -> tuple[list[str], int]:
    raw: list[Any] = await ctx.deps.redis.lrange(ctx.target, 0, SCAN_LIMIT - 1)
    now = ctx.deps.now()
    items = [r.decode() if isinstance(r, bytes) else str(r) for r in raw]
    expired = [item for item in items if (at := _expires(item)) is not None and at < now]
    return expired, len(items)


class PurgeExpiredQueue(Action):
    code = CODE
    name = "清除過期的佇列訊息"
    description = "刪掉 Celery 佇列裡已過期（expires 已過）的訊息；沒有 expires 的訊息不動"
    target_type = "queue"
    target_hint = "佇列名稱（agents 或 ops）"

    def suggest_target(self, incident: Incident) -> str | None:
        if incident.rule_code == QUEUE_BACKLOG and incident.target:
            return incident.target
        return None

    async def precheck(self, ctx: ActionContext) -> CheckResult:
        if ctx.target not in ctx.deps.allowed_queues:
            return CheckResult(
                False,
                f"佇列 {ctx.target or '（未指定）'} 不在可處理的清單裡",
                {"allowed": list(ctx.deps.allowed_queues)},
            )
        try:
            expired, scanned = await _expired(ctx)
        except Exception as exc:
            return CheckResult(False, f"Redis 暫時無法使用（{type(exc).__name__}）")
        details = {"queue": ctx.target, "scanned": scanned, "expired": len(expired)}
        if not expired:
            return CheckResult(False, "佇列裡沒有過期的訊息，不需要清除", details)
        ctx.state["expired"] = len(expired)
        return CheckResult(True, f"佇列 {ctx.target} 有 {len(expired)} 筆過期訊息", details)

    async def execute(self, ctx: ActionContext) -> ExecutionResult:
        expired, _ = await _expired(ctx)
        removed = 0
        for item in expired:
            removed += int(await ctx.deps.redis.lrem(ctx.target, 1, item))
        return ExecutionResult(
            f"已從 {ctx.target} 刪除 {removed} 筆過期訊息",
            {"queue": ctx.target, "removed": removed},
        )

    async def verify(self, ctx: ActionContext) -> VerificationResult:
        expired, scanned = await _expired(ctx)
        details = {"queue": ctx.target, "scanned": scanned, "expired": len(expired)}
        if expired:
            return VerificationResult(False, f"仍有 {len(expired)} 筆過期訊息", details)
        return VerificationResult(True, "佇列裡已沒有過期訊息", details)
