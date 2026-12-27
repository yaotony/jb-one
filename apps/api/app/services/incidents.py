"""異常紀錄（incident）的狀態機、建立與合併、時間軸事件與 SSE 推播（#48）。api 與 worker 共用。

**狀態機**（非法轉換丟 `IllegalTransitionError`，API 回 409）：

```
open → acknowledged → diagnosing → auto_fixing → resolved
  ↘ diagnosing（A12 自動診斷）     ↘ waiting_human ↗   ↖ auto_fixing → waiting_human
                    ↘ waiting_human（人工直接接手，不經 AI 診斷）
waiting_human → diagnosing（重新診斷）／auto_fixing（人工按「執行建議的修復」）
acknowledged → auto_fixing（人工直接執行白名單動作）
任一狀態（false_positive 本身除外）→ false_positive
```

`acknowledged → waiting_human` 讓 Maintenance Agent 停用時，人也能把異常處理到關閉。#57 加上：
`open → diagnosing`（medium 以上的異常建立後 A12 自動接手）、`waiting_human → diagnosing`
（維運人員要求重新診斷）、`waiting_human／acknowledged → auto_fixing`（人工執行白名單動作，
與 Agent 走同一條路徑）。`resolved`／`false_positive` 是關閉狀態，寫 `resolved_at`。

**建立與合併**（`report_incident`）：Alertmanager webhook 與 worker 的內部事件都走這裡。
指紋＝規則代碼＋目標；以 advisory lock 串行化同指紋，找未關閉的那一筆：
- 沒有 → 建新的一筆（open），不在靜音時段時依嚴重度的通知路由通知（P7-h #60，
  `notification_routing`：預設 critical／high 平台內＋Teams＋Email、medium／low 只有平台內）。
- 有，且 `occurrence_key` 與上一次觸發相同（Alertmanager 的重複通知、worker 每分鐘掃到同一個
  卡住的任務）→ 只更新 `last_seen`，不寫事件（`repeated`）。
- 有，是新的一次觸發 → `occurrence_count + 1`、更新 `last_seen`，清掉「來源已恢復」（`merged`）。
- 規則存在但停用 → 不記錄（`ignored`）。

**事件**：每次建立、合併、恢復、狀態轉換、指派、備註、通知都寫一筆 `incident_events`，commit 後
`publish_events` 推到 Redis channel `ops:incidents`。SSE 事件型別依 `payload.kind`：

| SSE 型別 | kind |
|---|---|
| `incident.created` | created |
| `incident.updated` | merged、recovered、status_change、assigned |
| `incident.action` | 其他（note、notified、silenced；#57 的 diagnosis_*、precheck_*、action_*、 |
|  | verification_*） |

Redis 只是即時通知：SSE 串流會定期從資料庫補抓，推播失敗不會遺失事件。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import AlertRule, Incident, IncidentEvent
from app.models.incidents import CLOSED_INCIDENT_STATUSES, INCIDENT_STATUSES
from app.services import notifications
from app.services.alert_rule_catalog import RULES_BY_CODE
from app.services.alert_rules import active_silence, load_rule
from app.services.notification_routing import load_routing

logger = get_logger(__name__)

CHANNEL = "ops:incidents"
OPEN_STATUSES: tuple[str, ...] = tuple(
    s for s in INCIDENT_STATUSES if s not in CLOSED_INCIDENT_STATUSES
)
TRANSITIONS: dict[str, frozenset[str]] = {
    "open": frozenset({"acknowledged", "diagnosing", "false_positive"}),
    "acknowledged": frozenset({"diagnosing", "auto_fixing", "waiting_human", "false_positive"}),
    "diagnosing": frozenset({"auto_fixing", "waiting_human", "false_positive"}),
    "auto_fixing": frozenset({"resolved", "waiting_human", "false_positive"}),
    "waiting_human": frozenset({"diagnosing", "auto_fixing", "resolved", "false_positive"}),
    "resolved": frozenset({"false_positive"}),
    "false_positive": frozenset(),
}
SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}

STREAM_CREATED = "incident.created"
STREAM_UPDATED = "incident.updated"
STREAM_ACTION = "incident.action"
STREAM_EVENT_TYPES = (STREAM_CREATED, STREAM_UPDATED, STREAM_ACTION)
_UPDATED_KINDS = frozenset({"merged", "recovered", "status_change", "assigned"})

FINGERPRINT_MAX = 255
TARGET_MAX = 255
TITLE_MAX = 200
NOTE_MAX = 2000

Actor = Literal["system", "agent", "user"]
Source = Literal["alertmanager", "internal"]
Outcome = Literal["created", "merged", "repeated", "ignored"]


class IllegalTransitionError(Exception):
    def __init__(self, current: str, target: str) -> None:
        super().__init__(f"異常紀錄目前是「{current}」，不能轉成「{target}」")
        self.current = current
        self.target = target


class IncidentClosedError(Exception):
    """已關閉（resolved／false_positive）的異常不能再指派。"""


def now() -> datetime:
    return datetime.now(UTC)


def allowed_transitions(current: str) -> frozenset[str]:
    return TRANSITIONS.get(current, frozenset())


def check_transition(current: str, target: str) -> None:
    if target not in allowed_transitions(current):
        raise IllegalTransitionError(current, target)


def is_closed(incident: Incident) -> bool:
    return incident.status in CLOSED_INCIDENT_STATUSES


def fingerprint_of(rule_code: str, target: str) -> str:
    value = f"{rule_code}:{target}"
    if len(value) <= FINGERPRINT_MAX:
        return value
    digest = hashlib.sha256(value.encode()).hexdigest()
    return f"{rule_code[:150]}:sha256:{digest}"


def stream_event_type(event: IncidentEvent) -> str:
    kind = (event.payload or {}).get("kind")
    if kind == "created":
        return STREAM_CREATED
    if kind in _UPDATED_KINDS:
        return STREAM_UPDATED
    return STREAM_ACTION


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


@dataclass
class PendingEvent:
    """已寫入（未必已 commit）的事件與它所屬的異常；commit 後交給 `publish_events`。"""

    event: IncidentEvent
    incident: Incident


async def record_event(
    session: AsyncSession,
    incident: Incident,
    *,
    type_: str,
    kind: str,
    actor: Actor = "system",
    actor_user_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    data: dict[str, Any] | None = None,
    **fields: Any,
) -> PendingEvent:
    """`data` 與 `fields` 合併成 payload（`data` 給 from／to 這類不能當參數名稱的鍵）。"""
    event = IncidentEvent(
        incident_id=incident.id,
        type=type_,
        actor=actor,
        actor_user_id=actor_user_id,
        task_id=task_id,
        payload=_jsonable({"kind": kind, **(data or {}), **fields}),
    )
    session.add(event)
    await session.flush()
    await session.refresh(event)
    return PendingEvent(event, incident)


def incident_brief(incident: Incident) -> dict[str, Any]:
    return {
        "id": str(incident.id),
        "rule_code": incident.rule_code,
        "title": incident.title,
        "severity": incident.severity,
        "status": incident.status,
        "service": incident.service,
        "application_id": None if incident.application_id is None else str(incident.application_id),
        "occurrence_count": incident.occurrence_count,
        "last_seen": incident.last_seen.isoformat(),
        "assigned_to": None if incident.assigned_to is None else str(incident.assigned_to),
        "source_recovered_at": (
            None
            if incident.source_recovered_at is None
            else incident.source_recovered_at.isoformat()
        ),
    }


def serialize_event(event: IncidentEvent, incident: Incident | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": event.id,
        "incident_id": str(event.incident_id),
        "event_type": stream_event_type(event),
        "type": event.type,
        "actor": event.actor,
        "actor_user_id": None if event.actor_user_id is None else str(event.actor_user_id),
        "task_id": None if event.task_id is None else str(event.task_id),
        "payload": event.payload,
        "created_at": event.created_at.isoformat(),
    }
    if incident is not None:
        data["incident"] = incident_brief(incident)
    return data


async def publish_events(redis: Redis, events: Sequence[PendingEvent]) -> None:
    """已 commit 的事件推到 Redis；失敗只記日誌（SSE 串流會從資料庫補抓）。"""
    for item in events:
        try:
            await redis.publish(
                CHANNEL, json.dumps(serialize_event(item.event, item.incident), ensure_ascii=False)
            )
        except Exception:
            logger.warning("incident_event_publish_failed", event_id=item.event.id, exc_info=True)


async def publish_events_to(redis_url: str | None, events: Sequence[PendingEvent]) -> None:
    """沒有現成 Redis client 的地方（例如備份服務）：開一條短連線推播；沒設定就略過。"""
    if not events or not redis_url:
        return
    client: Redis = Redis.from_url(redis_url, decode_responses=True)
    try:
        await publish_events(client, events)
    finally:
        await client.aclose()


# ---- 建立與合併 ----


@dataclass
class IncidentSignal:
    """一次「這條規則對這個目標觸發了」的訊號（Alertmanager 告警或 worker 偵測到的內部事件）。"""

    rule_code: str
    target: str = ""
    source: Source = "internal"
    title: str | None = None
    summary: str | None = None
    severity: str | None = None
    service: str | None = None
    application_id: uuid.UUID | None = None
    occurrence_key: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    task_id: uuid.UUID | None = None
    observed_at: datetime | None = None


@dataclass
class ReportOutcome:
    outcome: Outcome
    incident: Incident | None
    events: list[PendingEvent] = field(default_factory=list)
    silenced: bool = False
    notified: int = 0


async def _lock_fingerprint(session: AsyncSession, fingerprint: str) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:fp))"), {"fp": f"incident:{fingerprint}"}
    )


async def find_open(session: AsyncSession, fingerprint: str) -> Incident | None:
    incident: Incident | None = await session.scalar(
        select(Incident)
        .where(Incident.fingerprint == fingerprint, Incident.status.in_(OPEN_STATUSES))
        .with_for_update()
    )
    return incident


async def _last_occurrence_key(session: AsyncSession, incident_id: uuid.UUID) -> str | None:
    payload: dict[str, Any] | None = await session.scalar(
        select(IncidentEvent.payload)
        .where(
            IncidentEvent.incident_id == incident_id,
            IncidentEvent.type == "alert",
            IncidentEvent.payload["kind"].astext.in_(("created", "merged")),
        )
        .order_by(IncidentEvent.id.desc())
        .limit(1)
    )
    value = (payload or {}).get("occurrence_key")
    return value if isinstance(value, str) else None


def _severity_for(signal: IncidentSignal, rule: AlertRule | None) -> str:
    if rule is not None:
        return rule.severity
    if signal.severity in SEVERITY_RANK:
        return signal.severity
    definition = RULES_BY_CODE.get(signal.rule_code)
    return definition.severity if definition else "medium"


def _title_for(signal: IncidentSignal) -> str:
    definition = RULES_BY_CODE.get(signal.rule_code)
    title = signal.title or (definition.name if definition else signal.rule_code)
    if signal.target and not signal.title:
        title = f"{title}：{signal.target}"
    return title[:TITLE_MAX]


async def report_incident(session: AsyncSession, signal: IncidentSignal) -> ReportOutcome:
    """建立或合併一筆異常（在呼叫端的交易裡；commit 後呼叫 `publish_events(outcome.events)`）。"""
    moment = signal.observed_at or now()
    rule_code = signal.rule_code[:100]
    target = signal.target[:TARGET_MAX]
    rule = await load_rule(session, rule_code)
    if rule is not None and not rule.enabled:
        logger.info("incident_ignored_rule_disabled", rule_code=rule_code, target=target)
        return ReportOutcome("ignored", None)
    fingerprint = fingerprint_of(rule_code, target)
    await _lock_fingerprint(session, fingerprint)
    severity = _severity_for(signal, rule)

    existing = await find_open(session, fingerprint)
    if existing is not None:
        return await _merge(session, existing, signal, severity, moment)

    definition = RULES_BY_CODE.get(rule_code)
    incident = Incident(
        rule_code=rule_code,
        target=target,
        fingerprint=fingerprint,
        severity=severity,
        status="open",
        source=signal.source,
        service=signal.service or (definition.service if definition else None),
        application_id=signal.application_id,
        title=_title_for(signal),
        summary=signal.summary,
        first_seen=moment,
        last_seen=moment,
        occurrence_count=1,
    )
    session.add(incident)
    await session.flush()
    created = await record_event(
        session,
        incident,
        type_="alert",
        kind="created",
        task_id=signal.task_id,
        source=signal.source,
        rule_code=rule_code,
        target=target,
        severity=severity,
        occurrence_key=signal.occurrence_key,
        observed_at=moment,
        details=signal.details,
    )
    outcome = ReportOutcome("created", incident, [created])
    routing = await load_routing(session)
    if routing.channels_for(severity):
        silence = active_silence(rule, moment)
        if silence is not None:
            outcome.silenced = True
            outcome.events.append(
                await record_event(
                    session,
                    incident,
                    type_="note",
                    kind="silenced",
                    silence_id=str(silence.id),
                    silence_ends_at=silence.ends_at.isoformat(),
                    reason=silence.reason,
                )
            )
        else:
            delivery = await notifications.notify_incident(session, incident, routing)
            outcome.notified = delivery.recipients
            outcome.events.append(
                await record_event(
                    session,
                    incident,
                    type_="note",
                    kind="notified",
                    channels=list(delivery.channels),
                    recipients=delivery.recipients,
                )
            )
    logger.info(
        "incident_created",
        incident_id=str(incident.id),
        rule_code=rule_code,
        severity=severity,
        source=signal.source,
        silenced=outcome.silenced,
    )
    return outcome


async def _merge(
    session: AsyncSession,
    incident: Incident,
    signal: IncidentSignal,
    severity: str,
    moment: datetime,
) -> ReportOutcome:
    incident.last_seen = max(incident.last_seen, moment)
    if (
        signal.occurrence_key is not None
        and incident.source_recovered_at is None
        and signal.occurrence_key == await _last_occurrence_key(session, incident.id)
    ):
        return ReportOutcome("repeated", incident)
    incident.occurrence_count += 1
    incident.source_recovered_at = None
    payload: dict[str, Any] = {
        "occurrence_count": incident.occurrence_count,
        "occurrence_key": signal.occurrence_key,
        "observed_at": moment,
        "details": signal.details,
    }
    if SEVERITY_RANK.get(severity, 0) > SEVERITY_RANK.get(incident.severity, 0):
        payload["severity_from"], payload["severity_to"] = incident.severity, severity
        incident.severity = severity
    event = await record_event(
        session, incident, type_="alert", kind="merged", task_id=signal.task_id, data=payload
    )
    return ReportOutcome("merged", incident, [event])


async def mark_recovered(
    session: AsyncSession, rule_code: str, target: str, *, recovered_at: datetime | None = None
) -> PendingEvent | None:
    """來源回報已恢復（Alertmanager resolved）：只記事件與時間，不關閉異常。"""
    fingerprint = fingerprint_of(rule_code[:100], target[:TARGET_MAX])
    await _lock_fingerprint(session, fingerprint)
    incident = await find_open(session, fingerprint)
    if incident is None or incident.source_recovered_at is not None:
        return None
    moment = recovered_at or now()
    incident.source_recovered_at = moment
    return await record_event(
        session, incident, type_="alert", kind="recovered", recovered_at=moment
    )


# ---- 狀態轉換、指派、備註 ----


async def transition(
    session: AsyncSession,
    incident: Incident,
    target: str,
    *,
    actor: Actor,
    actor_user_id: uuid.UUID | None = None,
    note: str | None = None,
    task_id: uuid.UUID | None = None,
) -> PendingEvent:
    """套用狀態轉換並寫 `status_change` 事件；呼叫端要先鎖住異常（`with_for_update`）。"""
    previous = incident.status
    check_transition(previous, target)
    moment = now()
    incident.status = target
    if target in CLOSED_INCIDENT_STATUSES:
        incident.resolved_at = moment
    return await record_event(
        session,
        incident,
        type_="status_change",
        kind="status_change",
        actor=actor,
        actor_user_id=actor_user_id,
        task_id=task_id,
        data={"from": previous, "to": target, "note": note},
    )


async def assign(
    session: AsyncSession,
    incident: Incident,
    assignee_id: uuid.UUID | None,
    *,
    actor_user_id: uuid.UUID | None,
    note: str | None = None,
    actor: Actor = "user",
) -> PendingEvent | None:
    """指派（`assignee_id=None` 取消指派）；已關閉丟 `IncidentClosedError`，沒變化回 None。"""
    if is_closed(incident):
        raise IncidentClosedError
    if incident.assigned_to == assignee_id and note is None:
        return None
    previous = incident.assigned_to
    incident.assigned_to = assignee_id
    return await record_event(
        session,
        incident,
        type_="note",
        kind="assigned",
        actor=actor,
        actor_user_id=actor_user_id,
        data={"from": previous, "to": assignee_id, "note": note},
    )


async def add_note(
    session: AsyncSession,
    incident: Incident,
    note: str,
    *,
    actor_user_id: uuid.UUID | None,
    actor: Actor = "user",
) -> PendingEvent:
    return await record_event(
        session,
        incident,
        type_="note",
        kind="note",
        actor=actor,
        actor_user_id=actor_user_id,
        note=note,
    )


async def escalate_to_human(
    session: AsyncSession,
    incident: Incident,
    note: str,
    *,
    actor: Actor,
    actor_user_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    notify: bool = True,
) -> list[PendingEvent]:
    """轉「待人工處置」（目前狀態允許時）並通知有 `ops.incidents.manage` 的人（#57）。

    Maintenance Agent 診斷未完成、需要看資料、白名單動作被拒絕或驗證失敗時都走這裡；
    通知寫一筆 `notified` 事件（`reason`＝原因）。呼叫端要先鎖住異常。
    """
    events: list[PendingEvent] = []
    if "waiting_human" in allowed_transitions(incident.status):
        events.append(
            await transition(
                session,
                incident,
                "waiting_human",
                actor=actor,
                actor_user_id=actor_user_id,
                note=note,
                task_id=task_id,
            )
        )
    if notify:
        delivery = await notifications.notify_waiting_human(session, incident, note)
        events.append(
            await record_event(
                session,
                incident,
                type_="note",
                kind="notified",
                channels=list(delivery.channels),
                recipients=delivery.recipients,
                reason=note,
            )
        )
    return events
