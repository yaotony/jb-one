"""`/api/v1/ops/alert-rules`、`/api/v1/ops/silences`：告警規則與靜音時段（維運中心，#48）。

| 端點 | 權限 |
|---|---|
| `GET /ops/alert-rules`、`GET /ops/silences` | `ops.incidents.read` |
| `PATCH /ops/alert-rules/{code}`、`POST .../{code}/enable`、`/disable` | `ops.rules.manage` |
| `POST /ops/silences`、`PATCH`／`DELETE /ops/silences/{id}` | `ops.rules.manage` |

- 規則集合固定（`app/services/alert_rule_catalog.py`），只能改閾值、嚴重度與開關。Prometheus 規則
  變更後交給 worker（佇列 `ops`）重新產生 rules 檔並 reload；佇列不可用時回 `rules_sync=failed`，
  worker 的定期同步（`OPS_RULES_SYNC_INTERVAL_SECONDS`）會補上。
- 靜音時段屬於某一條規則（存在 `alert_rules.silence_windows`）；期間內這條規則的異常照常記錄，
  但不建立通知。結束超過 30 天的時段在下次寫入時清掉。
- 每次變更寫稽核（`ops.alert_rule.*`、`ops.silence.*`）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, require_permissions
from app.core.database import get_session
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AlertRule
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.incidents import (
    AlertRuleChange,
    AlertRuleItem,
    AlertRulePatch,
    SilenceCreate,
    SilenceItem,
    SilencePatch,
    ThresholdSpecItem,
)
from app.services.alert_rule_catalog import RULES_BY_CODE, RuleDefinition
from app.services.alert_rules import (
    SILENCE_HISTORY_DAYS,
    Silence,
    ThresholdError,
    effective_thresholds,
    parse_silences,
    stored_thresholds,
    validate_thresholds,
)
from app.services.audit import AuditRecorder, get_audit_recorder

logger = get_logger(__name__)

router = APIRouter(tags=["ops-alert-rules"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuditDep = Annotated[AuditRecorder, Depends(get_audit_recorder)]
ReadUser = Annotated[CurrentUser, Depends(require_permissions("ops.incidents.read"))]
RulesUser = Annotated[CurrentUser, Depends(require_permissions("ops.rules.manage"))]

MAX_SILENCE_DAYS = 31
_RULE_NOT_FOUND = "找不到這條告警規則"
_SILENCE_NOT_FOUND = "找不到這個靜音時段"
SyncStatus = Literal["queued", "failed", "not_needed"]


def _errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": ErrorResponse} for code in codes}


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def silence_item(silence: Silence, moment: datetime) -> SilenceItem:
    return SilenceItem(
        id=silence.id,
        rule_code=silence.rule_code,
        starts_at=silence.starts_at,
        ends_at=silence.ends_at,
        reason=silence.reason,
        created_by=silence.created_by,
        created_at=silence.created_at,
        updated_at=silence.updated_at,
        active=silence.active_at(moment),
    )


def rule_item(rule: AlertRule, definition: RuleDefinition) -> AlertRuleItem:
    moment = _now()
    return AlertRuleItem(
        code=rule.code,
        name=definition.name,
        description=rule.description,
        source=definition.source,
        severity=rule.severity,
        enabled=rule.enabled,
        thresholds=effective_thresholds(definition, rule.thresholds or {}),
        threshold_specs=[
            ThresholdSpecItem(
                key=s.key,
                label=s.label,
                unit=s.unit,
                default=s.default,
                minimum=s.minimum,
                maximum=s.maximum,
                integer=s.integer,
            )
            for s in definition.thresholds
        ],
        silences=[
            silence_item(s, moment)
            for s in sorted(parse_silences(rule), key=lambda s: s.starts_at)
            if s.ends_at > moment
        ],
        updated_by=rule.updated_by,
        updated_at=rule.updated_at,
    )


async def _rule(
    session: AsyncSession, code: str, *, lock: bool = False
) -> tuple[AlertRule, RuleDefinition]:
    definition = RULES_BY_CODE.get(code)
    stmt = select(AlertRule).where(AlertRule.code == code)
    if lock:
        stmt = stmt.with_for_update()
    rule = await session.scalar(stmt) if definition else None
    if rule is None or definition is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _RULE_NOT_FOUND)
    return rule, definition


def _enqueue_sync(request: Request, definition: RuleDefinition) -> SyncStatus:
    """Prometheus 規則變更後交給 worker 重新產生 rules 檔。

    測試可用 `app.state.enqueue_rules_sync` 換掉。
    """
    if definition.source != "prometheus":
        return "not_needed"
    enqueue = getattr(request.app.state, "enqueue_rules_sync", None)
    if enqueue is None:
        from jb_one_worker.ops_monitor.tasks import enqueue_sync_alert_rules

        enqueue = enqueue_sync_alert_rules
    try:
        enqueue()
    except Exception:
        logger.exception("alert_rules_sync_enqueue_failed")
        return "failed"
    return "queued"


async def _save_rule(
    request: Request,
    session: AsyncSession,
    audit: AuditRecorder,
    rule: AlertRule,
    definition: RuleDefinition,
    action: str,
    changes: list[dict[str, Any]],
    current: CurrentUser,
) -> SuccessResponse[AlertRuleChange]:
    if not changes:
        return SuccessResponse(
            data=AlertRuleChange(rule=rule_item(rule, definition), rules_sync="not_needed")
        )
    rule.updated_by = current.user.id
    await session.commit()
    await session.refresh(rule)
    await audit.record(action, "alert_rule", rule.id, {"code": rule.code, "changes": changes})
    sync = _enqueue_sync(request, definition)
    return SuccessResponse(data=AlertRuleChange(rule=rule_item(rule, definition), rules_sync=sync))


# ---- 規則 ----


@router.get(
    "/ops/alert-rules",
    response_model=SuccessResponse[list[AlertRuleItem]],
    responses=_errors(401, 403),
)
async def list_alert_rules(
    _: ReadUser, session: SessionDep
) -> SuccessResponse[list[AlertRuleItem]]:
    rows = await session.scalars(select(AlertRule).order_by(AlertRule.code))
    return SuccessResponse(
        data=[rule_item(row, RULES_BY_CODE[row.code]) for row in rows if row.code in RULES_BY_CODE]
    )


@router.patch(
    "/ops/alert-rules/{code}",
    response_model=SuccessResponse[AlertRuleChange],
    responses=_errors(401, 403, 404, 422),
)
async def update_alert_rule(
    request: Request,
    code: str,
    payload: AlertRulePatch,
    current: RulesUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[AlertRuleChange]:
    """調整閾值（只給要改的鍵）或嚴重度；超出範圍或沒有這個閾值回 422。"""
    rule, definition = await _rule(session, code, lock=True)
    changes: list[dict[str, Any]] = []
    if payload.thresholds is not None:
        before = effective_thresholds(definition, rule.thresholds or {})
        try:
            after = validate_thresholds(definition, rule.thresholds or {}, payload.thresholds)
        except ThresholdError as exc:
            raise AppError(
                422, ErrorCode.VALIDATION_ERROR, str(exc), details=[{"field": "thresholds"}]
            ) from None
        for key, value in after.items():
            if before.get(key) != value:
                changes.append({"field": f"thresholds.{key}", "from": before.get(key), "to": value})
        rule.thresholds = stored_thresholds(after)
    if payload.severity is not None and payload.severity != rule.severity:
        changes.append({"field": "severity", "from": rule.severity, "to": payload.severity})
        rule.severity = payload.severity
    return await _save_rule(
        request, session, audit, rule, definition, "ops.alert_rule.updated", changes, current
    )


async def _set_enabled(
    request: Request,
    code: str,
    enabled: bool,
    current: CurrentUser,
    session: AsyncSession,
    audit: AuditRecorder,
) -> SuccessResponse[AlertRuleChange]:
    rule, definition = await _rule(session, code, lock=True)
    changes: list[dict[str, Any]] = []
    if rule.enabled != enabled:
        changes.append({"field": "enabled", "from": rule.enabled, "to": enabled})
        rule.enabled = enabled
    action = "ops.alert_rule.enabled" if enabled else "ops.alert_rule.disabled"
    return await _save_rule(request, session, audit, rule, definition, action, changes, current)


@router.post(
    "/ops/alert-rules/{code}/enable",
    response_model=SuccessResponse[AlertRuleChange],
    responses=_errors(401, 403, 404),
)
async def enable_alert_rule(
    request: Request, code: str, current: RulesUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[AlertRuleChange]:
    return await _set_enabled(request, code, True, current, session, audit)


@router.post(
    "/ops/alert-rules/{code}/disable",
    response_model=SuccessResponse[AlertRuleChange],
    responses=_errors(401, 403, 404),
)
async def disable_alert_rule(
    request: Request, code: str, current: RulesUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[AlertRuleChange]:
    """停用後：Prometheus 規則從 rules 檔移除；內部事件不再建立異常（已有的異常不受影響）。"""
    return await _set_enabled(request, code, False, current, session, audit)


# ---- 靜音時段 ----


def _validate_window(starts_at: datetime, ends_at: datetime, *, moment: datetime) -> None:
    if ends_at <= starts_at:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "結束時間必須晚於開始時間")
    if ends_at <= moment:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, "結束時間必須在未來")
    if ends_at - starts_at > timedelta(days=MAX_SILENCE_DAYS):
        raise AppError(422, ErrorCode.VALIDATION_ERROR, f"靜音時段最長 {MAX_SILENCE_DAYS} 天")


def _store(rule: AlertRule, silences: list[Silence], moment: datetime) -> None:
    cutoff = moment - timedelta(days=SILENCE_HISTORY_DAYS)
    rule.silence_windows = [s.to_json() for s in silences if s.ends_at >= cutoff]


async def _find_silence(
    session: AsyncSession, silence_id: uuid.UUID
) -> tuple[AlertRule, list[Silence], Silence]:
    rule = await session.scalar(
        select(AlertRule)
        .where(AlertRule.silence_windows.contains([{"id": str(silence_id)}]))
        .with_for_update()
    )
    silences = parse_silences(rule) if rule is not None else []
    found = next((s for s in silences if s.id == silence_id), None)
    if rule is None or found is None:
        raise AppError(404, ErrorCode.NOT_FOUND, _SILENCE_NOT_FOUND)
    return rule, silences, found


@router.get(
    "/ops/silences",
    response_model=SuccessResponse[list[SilenceItem]],
    responses=_errors(401, 403, 422),
)
async def list_silences(
    _: ReadUser,
    session: SessionDep,
    rule_code: Annotated[str | None, Query(max_length=100)] = None,
    include_expired: Annotated[bool, Query(description="包含已結束的時段（保留 30 天）")] = False,
) -> SuccessResponse[list[SilenceItem]]:
    stmt = select(AlertRule).order_by(AlertRule.code)
    if rule_code:
        stmt = stmt.where(AlertRule.code == rule_code)
    moment = _now()
    items = [
        silence_item(s, moment)
        for rule in await session.scalars(stmt)
        for s in parse_silences(rule)
        if include_expired or s.ends_at > moment
    ]
    items.sort(key=lambda s: (s.starts_at, s.rule_code))
    return SuccessResponse(data=items)


@router.post(
    "/ops/silences",
    status_code=201,
    response_model=SuccessResponse[SilenceItem],
    responses=_errors(401, 403, 404, 422),
)
async def create_silence(
    payload: SilenceCreate, current: RulesUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[SilenceItem]:
    """新增靜音時段：期間內這條規則的異常只記錄不通知。"""
    rule, _definition = await _rule(session, payload.rule_code, lock=True)
    moment = _now()
    starts_at, ends_at = _aware(payload.starts_at), _aware(payload.ends_at)
    _validate_window(starts_at, ends_at, moment=moment)
    silence = Silence(
        id=uuid.uuid4(),
        rule_code=rule.code,
        starts_at=starts_at,
        ends_at=ends_at,
        reason=payload.reason.strip(),
        created_by=current.user.id,
        created_at=moment,
        updated_at=moment,
    )
    _store(rule, [*parse_silences(rule), silence], moment)
    await session.commit()
    await audit.record(
        "ops.silence.created",
        "alert_rule",
        rule.id,
        {"code": rule.code, "silence": silence.to_json()},
    )
    return SuccessResponse(data=silence_item(silence, moment))


@router.patch(
    "/ops/silences/{silence_id}",
    response_model=SuccessResponse[SilenceItem],
    responses=_errors(401, 403, 404, 422),
)
async def update_silence(
    silence_id: uuid.UUID,
    payload: SilencePatch,
    current: RulesUser,
    session: SessionDep,
    audit: AuditDep,
) -> SuccessResponse[SilenceItem]:
    rule, silences, found = await _find_silence(session, silence_id)
    moment = _now()
    starts_at = _aware(payload.starts_at) if payload.starts_at else found.starts_at
    ends_at = _aware(payload.ends_at) if payload.ends_at else found.ends_at
    _validate_window(starts_at, ends_at, moment=moment)
    updated = Silence(
        id=found.id,
        rule_code=rule.code,
        starts_at=starts_at,
        ends_at=ends_at,
        reason=payload.reason.strip() if payload.reason else found.reason,
        created_by=found.created_by,
        created_at=found.created_at,
        updated_at=moment,
    )
    _store(rule, [updated if s.id == found.id else s for s in silences], moment)
    await session.commit()
    await audit.record(
        "ops.silence.updated",
        "alert_rule",
        rule.id,
        {"code": rule.code, "from": found.to_json(), "to": updated.to_json()},
    )
    return SuccessResponse(data=silence_item(updated, moment))


@router.delete(
    "/ops/silences/{silence_id}",
    response_model=SuccessResponse[SilenceItem],
    responses=_errors(401, 403, 404),
)
async def delete_silence(
    silence_id: uuid.UUID, current: RulesUser, session: SessionDep, audit: AuditDep
) -> SuccessResponse[SilenceItem]:
    """刪除（提前結束）靜音時段；回傳被刪除的那筆。"""
    rule, silences, found = await _find_silence(session, silence_id)
    moment = _now()
    _store(rule, [s for s in silences if s.id != found.id], moment)
    await session.commit()
    await audit.record(
        "ops.silence.deleted",
        "alert_rule",
        rule.id,
        {"code": rule.code, "silence": found.to_json()},
    )
    return SuccessResponse(data=silence_item(found, moment))
