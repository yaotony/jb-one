"""outbox 事件投遞到 n8n（P6-a，#69；ADR-0011）：at-least-once、HMAC 簽章、退避、告警。

投遞程序（`jb_one_worker.dispatcher`）每一輪呼叫 `OutboxDispatcher.dispatch_once()`：

1. **認領**：一個交易內 `SELECT … FOR UPDATE SKIP LOCKED` 撈
   `status='pending' AND next_attempt_at <= now AND (locked_until IS NULL OR locked_until <= now)`
   的事件（依發生時間），設 `locked_until`＝租約到期時間（整批送完的最長時間）後 commit。
   多個投遞程序同時跑不會拿到同一筆；送到一半程序掛掉，租約到期後會再送一次
   （所以是 at-least-once，n8n 要用事件 ID 去重）。
   流程副本（`target_flow_id` 有值，#62）若流程已不是 active，認領時直接改 failed
   （`流程未啟用，未投遞`），不送出。
2. **送出**：廣播事件 `POST N8N_WEBHOOK_URL`；流程副本
   `POST {N8N_INTERNAL_URL}/webhook/jb-one-flows/{flow_id}`。
   body 是 `envelope_bytes()`（同一個事件每次重送 body 完全相同），
   header 帶 `X-JB-Event-Id`、`X-JB-Event-Type`、`X-JB-Timestamp`、`X-JB-Signature`。
3. **結果**（每筆事件一個交易，先鎖通道狀態 `automation_delivery_state` 再鎖事件，
   鎖的順序固定，多副本不會死結；回寫時清掉 `locked_until`）：
   - 2xx → delivered；
   - 5xx、404（n8n 的 webhook 尚未註冊，例如重啟中或流程停用）、408、425、429、逾時、連線錯誤
     → attempts+1、`next_attempt_at = now + min(base × 2^(attempts-1), max)`（429 有 Retry-After
     時取較大者）、記 `last_error`，留在 pending 直到成功（不設重試次數上限，事件不遺失）；
   - 其他 4xx（400、401 驗章失敗、403、413、422…）→ failed，不再重試（要人工處理後改回 pending）。
4. **告警**：通道連續失敗（不論可否重試）達 `AUTOMATION_ALERT_FAILURE_THRESHOLD` 次，或從第一次失敗
   起超過 `AUTOMATION_ALERT_AFTER_SECONDS` 秒，寫一筆稽核 `automation.delivery_failed`（同一段異常
   只寫一次）；交易 commit 後再交給 `alerter`（P6-c，#63：寄 Email／Teams 給具 `automation.manage`
   的使用者，見 `app/services/automation_alerts.py`；沒設定告警連線時沒有 alerter，只有稽核）。
   之後第一次成功寫 `automation.delivery_recovered`，並把退避中、沒有被認領的事件
   改成立即可送，讓積壓的事件馬上補投。已知限制：通道狀態在任何一筆成功時歸零，所以「只有某一筆
   一直回 5xx、其他都成功」不會告警（只有 warning 日誌與 `attempts`／`last_error`）。

簽章：`X-JB-Signature: sha256=<hex>`，
`hex = HMAC-SHA256(N8N_WEBHOOK_SECRET, f"{timestamp}." + body)`；
`timestamp` 是送出當下的 Unix 秒數（`X-JB-Timestamp`）。接收端要用原始 body 驗章、
檢查時間差（建議 ±300 秒）並以事件 ID 去重。見 `integrations/n8n/README.md`。
"""

from __future__ import annotations

import hmac
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AutomationSettings
from app.core.logging import get_logger
from app.models import AutomationDeliveryState, AutomationFlow, EventOutbox
from app.models.automation import N8N_CHANNEL
from app.services.audit import system_entry
from app.services.automation_flows import flow_webhook_path

logger = get_logger(__name__)

SCHEMA_VERSION = 1
EVENT_ID_HEADER = "X-JB-Event-Id"
EVENT_TYPE_HEADER = "X-JB-Event-Type"
TIMESTAMP_HEADER = "X-JB-Timestamp"
SIGNATURE_HEADER = "X-JB-Signature"
SIGNATURE_PREFIX = "sha256="
USER_AGENT = "jb-one-event-dispatcher/1"

DELIVERY_FAILED_ACTION = "automation.delivery_failed"
DELIVERY_RECOVERED_ACTION = "automation.delivery_recovered"
AUDIT_RESOURCE_TYPE = "automation_channel"

# 可重試的 HTTP 狀態（其餘 4xx 視為永久失敗）
RETRYABLE_4XX = frozenset({404, 408, 425, 429})
_ERROR_MAX_LENGTH = 500
_BODY_SNIPPET_LENGTH = 200

Clock = Callable[[], datetime]
Alerter = Callable[[dict[str, Any]], Awaitable[None]]


def _utcnow() -> datetime:
    return datetime.now(UTC)


# ---- 封包與簽章 ----


def envelope(event: EventOutbox) -> dict[str, Any]:
    """送到 n8n 的 JSON（事件 ID 同時在 header 與 body）。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": str(event.id),
        "event_type": event.event_type,
        "occurred_at": event.occurred_at.astimezone(UTC).isoformat(),
        "project_id": None if event.project_id is None else str(event.project_id),
        "actor_user_id": None if event.actor_user_id is None else str(event.actor_user_id),
        "data": event.payload,
    }


def envelope_bytes(event: EventOutbox) -> bytes:
    """穩定的序列化：key 排序、無空白、不跳脫非 ASCII；同一事件每次重送 bytes 相同。"""
    return json.dumps(
        envelope(event), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, "sha256")
    return SIGNATURE_PREFIX + digest.hexdigest()


def verify_signature(
    secret: str,
    *,
    timestamp: str,
    body: bytes,
    signature: str,
    tolerance_seconds: int = 300,
    now: float | None = None,
) -> bool:
    """接收端的驗章參考實作（n8n 範例流程的 JavaScript 版與此一致；測試也用它）。"""
    try:
        sent = int(timestamp)
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - sent) > tolerance_seconds:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)


def signed_headers(
    event_id: uuid.UUID, event_type: str, body: bytes, *, secret: str, timestamp: str
) -> dict[str, str]:
    return {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": USER_AGENT,
        EVENT_ID_HEADER: str(event_id),
        EVENT_TYPE_HEADER: event_type,
        TIMESTAMP_HEADER: timestamp,
        SIGNATURE_HEADER: sign(secret, timestamp, body),
    }


# ---- 投遞結果 ----


@dataclass(frozen=True)
class Outcome:
    kind: str  # delivered／retry／failed
    error: str | None = None
    retry_after: float | None = None


@dataclass
class DispatchReport:
    skipped: bool = False
    claimed: int = 0
    delivered: int = 0
    retried: int = 0
    failed: int = 0
    event_ids: list[uuid.UUID] = field(default_factory=list)


def _short(text: str) -> str:
    return text if len(text) <= _ERROR_MAX_LENGTH else text[: _ERROR_MAX_LENGTH - 1] + "…"


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        return None


def classify(response: httpx.Response) -> Outcome:
    status = response.status_code
    if 200 <= status < 300:
        return Outcome("delivered")
    snippet = response.text[:_BODY_SNIPPET_LENGTH].strip()
    error = _short(f"HTTP {status}" + (f"：{snippet}" if snippet else ""))
    if status >= 500 or status in RETRYABLE_4XX:
        return Outcome("retry", error, _retry_after(response) if status == 429 else None)
    return Outcome("failed", error)


def backoff_seconds(settings: AutomationSettings, attempts: int) -> float:
    """第 attempts 次失敗後要等幾秒：base × 2^(attempts-1)，上限 max。"""
    exponent = min(max(attempts - 1, 0), 30)
    return float(
        min(
            settings.automation_retry_base_seconds * (2**exponent),
            settings.automation_retry_max_seconds,
        )
    )


# ---- 投遞程序 ----


class OutboxDispatcher:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: AutomationSettings,
        client: httpx.AsyncClient,
        *,
        clock: Clock = _utcnow,
        alerter: Alerter | None = None,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._client = client
        self._clock = clock
        self._alerter = alerter

    @property
    def lease_seconds(self) -> float:
        """認領後多久沒有回寫結果就可以再被認領：整批每筆都逾時的總時間再加 60 秒。"""
        settings = self._settings
        return (
            settings.automation_delivery_batch_size * settings.automation_delivery_timeout_seconds
            + 60
        )

    async def dispatch_once(self) -> DispatchReport:
        """送一批到期的事件；沒有設定 webhook 時直接略過（事件留在 outbox）。"""
        if not self._settings.delivery_enabled:
            return DispatchReport(skipped=True)
        claimed = await self._claim()
        report = DispatchReport(claimed=len(claimed))
        for event_id, body, event_type, target_flow_id in claimed:
            outcome = await self._send(event_id, event_type, body, target_flow_id)
            await self._record(event_id, outcome)
            report.event_ids.append(event_id)
            if outcome.kind == "delivered":
                report.delivered += 1
            elif outcome.kind == "retry":
                report.retried += 1
            else:
                report.failed += 1
        return report

    async def _claim(self) -> list[tuple[uuid.UUID, bytes, str, uuid.UUID | None]]:
        now = self._clock()
        async with self._factory() as session:
            rows = list(
                await session.scalars(
                    select(EventOutbox)
                    .where(
                        EventOutbox.status == "pending",
                        EventOutbox.next_attempt_at <= now,
                        _not_leased(now),
                    )
                    .order_by(EventOutbox.occurred_at, EventOutbox.created_at)
                    .limit(self._settings.automation_delivery_batch_size)
                    .with_for_update(skip_locked=True)
                )
            )
            targets = {row.target_flow_id for row in rows if row.target_flow_id is not None}
            active: set[uuid.UUID] = set()
            if targets:
                active = set(
                    await session.scalars(
                        select(AutomationFlow.id).where(
                            AutomationFlow.id.in_(targets), AutomationFlow.status == "active"
                        )
                    )
                )
            lease_until = now + timedelta(seconds=self.lease_seconds)
            claimed = []
            for row in rows:
                if row.target_flow_id is not None and row.target_flow_id not in active:
                    row.status = "failed"
                    row.last_error = "流程未啟用，未投遞"
                    row.locked_until = None
                    continue
                row.locked_until = lease_until
                claimed.append((row.id, envelope_bytes(row), row.event_type, row.target_flow_id))
            await session.commit()
        return claimed

    async def _send(
        self,
        event_id: uuid.UUID,
        event_type: str,
        body: bytes,
        target_flow_id: uuid.UUID | None = None,
    ) -> Outcome:
        settings = self._settings
        assert settings.n8n_webhook_url is not None  # noqa: S101 - delivery_enabled 已檢查
        url = (
            settings.n8n_webhook_url
            if target_flow_id is None
            else f"{settings.n8n_internal_url.rstrip('/')}/webhook/"
            f"{flow_webhook_path(target_flow_id)}"
        )
        headers = signed_headers(
            event_id,
            event_type,
            body,
            secret=settings.n8n_webhook_secret_value,
            timestamp=str(int(self._clock().timestamp())),
        )
        try:
            response = await self._client.post(
                url,
                content=body,
                headers=headers,
                timeout=settings.automation_delivery_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            return Outcome("retry", f"逾時（{type(exc).__name__}）")
        except httpx.HTTPError as exc:
            return Outcome("retry", f"連線失敗（{type(exc).__name__}）")
        return classify(response)

    async def _record(self, event_id: uuid.UUID, outcome: Outcome) -> None:
        alert = await self._record_outcome(event_id, outcome)
        if alert is not None and self._alerter is not None:
            try:
                await self._alerter(alert)
            except Exception:  # 告警寄送失敗不影響投遞
                logger.exception("automation_delivery_alert_notify_failed")

    async def _record_outcome(self, event_id: uuid.UUID, outcome: Outcome) -> dict[str, Any] | None:
        """回寫結果；這次剛好觸發告警時回傳告警內容（交易已 commit）。"""
        alert: dict[str, Any] | None = None
        now = self._clock()
        async with self._factory() as session:
            # 先鎖通道狀態再鎖事件（恢復時的批次 UPDATE 也是持有狀態鎖再動事件，順序一致不會死結）
            state = await _lock_state(session)
            event = await session.get(EventOutbox, event_id, with_for_update=True)
            if event is None or event.status != "pending":
                await session.rollback()
                return None
            event.attempts += 1
            event.locked_until = None
            if outcome.kind == "delivered":
                event.status = "delivered"
                event.delivered_at = now
                event.last_error = None
                await self._on_success(session, state, now)
                logger.info(
                    "automation_event_delivered",
                    event_id=str(event_id),
                    event_type=event.event_type,
                    attempts=event.attempts,
                )
            else:
                event.last_error = outcome.error
                if outcome.kind == "retry":
                    delay = backoff_seconds(self._settings, event.attempts)
                    if outcome.retry_after is not None:
                        delay = max(delay, outcome.retry_after)
                    event.next_attempt_at = now + timedelta(seconds=delay)
                else:
                    event.status = "failed"
                alert = await self._on_failure(session, state, now, outcome.error or "")
                logger.warning(
                    "automation_event_delivery_failed",
                    event_id=str(event_id),
                    event_type=event.event_type,
                    attempts=event.attempts,
                    retry=outcome.kind == "retry",
                    error=outcome.error,
                )
            await session.commit()
        return alert

    async def _on_failure(
        self, session: AsyncSession, state: AutomationDeliveryState, now: datetime, error: str
    ) -> dict[str, Any] | None:
        state.consecutive_failures += 1
        state.failing_since = state.failing_since or now
        state.last_failure_at = now
        state.last_error = error
        if state.alerting:
            return None
        settings = self._settings
        elapsed = (now - state.failing_since).total_seconds()
        if (
            state.consecutive_failures < settings.automation_alert_failure_threshold
            and elapsed < settings.automation_alert_after_seconds
        ):
            return None
        state.alerting = True
        pending = await session.scalar(
            select(func.count()).select_from(EventOutbox).where(EventOutbox.status == "pending")
        )
        details = {
            "channel": state.channel,
            "consecutive_failures": state.consecutive_failures,
            "failing_since": state.failing_since.isoformat(),
            "last_error": error,
            "pending_events": int(pending or 0),
        }
        session.add(
            system_entry(DELIVERY_FAILED_ACTION, AUDIT_RESOURCE_TYPE, state.channel, details)
        )
        logger.error("automation_delivery_alert", **details)
        return details

    async def _on_success(
        self, session: AsyncSession, state: AutomationDeliveryState, now: datetime
    ) -> None:
        if state.alerting:
            failing_since = state.failing_since or now
            details = {
                "channel": state.channel,
                "failed_attempts": state.consecutive_failures,
                "failing_since": failing_since.isoformat(),
                "recovered_at": now.isoformat(),
                "outage_seconds": int((now - failing_since).total_seconds()),
            }
            session.add(
                system_entry(DELIVERY_RECOVERED_ACTION, AUDIT_RESOURCE_TYPE, state.channel, details)
            )
            logger.info("automation_delivery_recovered", **details)
            # 恢復了：退避中、沒有被認領的事件立刻可送，積壓的事件馬上補投
            await session.execute(
                update(EventOutbox)
                .where(
                    EventOutbox.status == "pending",
                    EventOutbox.next_attempt_at > now,
                    _not_leased(now),
                )
                .values(next_attempt_at=now)
            )
        state.consecutive_failures = 0
        state.failing_since = None
        state.alerting = False
        state.last_success_at = now


def _not_leased(now: datetime) -> ColumnElement[bool]:
    return or_(EventOutbox.locked_until.is_(None), EventOutbox.locked_until <= now)


async def _lock_state(session: AsyncSession) -> AutomationDeliveryState:
    await session.execute(
        insert(AutomationDeliveryState)
        .values(channel=N8N_CHANNEL)
        .on_conflict_do_nothing(index_elements=[AutomationDeliveryState.channel])
    )
    state = await session.get(
        AutomationDeliveryState, N8N_CHANNEL, with_for_update=True, populate_existing=True
    )
    assert state is not None  # noqa: S101 - 上面剛確保存在
    return state
