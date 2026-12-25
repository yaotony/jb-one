"""`POST /api/v1/ops/alerts/webhook`：Alertmanager 告警進平台的單一入口（#48）。

- 認證：`Authorization: Bearer <OPS_ALERT_WEBHOOK_TOKEN>`（共享密鑰，常數時間比較）。沒帶、帶錯，
  或伺服器沒設定密鑰，一律 401（統一錯誤格式）；先驗密鑰再解析內容，未認證的請求不會被解析。
- 內容：Alertmanager webhook（version 4），一次最多 1000 則、1 MB。
- 每則告警正規化後交給 `app.services.incidents`：
  - `firing` → `report_incident`：建立或合併（指紋＝規則代碼＋目標）。規則代碼取 label
    `rule_code`（平台產生的規則都有），沒有時用 `alertname`；目標取 label `target`，沒有時由
    instance／job／provider／queue／datname／mountpoint 組成。同一次觸發（startsAt 相同）的重複
    通知只更新 `last_seen`。
  - `resolved` → `mark_recovered`：只標記「來源已恢復」並寫事件，**不會自動關閉**。
- 不需要使用者登入，也不寫稽核（每次呼叫都會留在 `incident_events`）。
- 有新建立的異常時，A12 Maintenance Agent 啟用的話立刻排自動診斷（medium 以上，#57）。
"""

from __future__ import annotations

import hmac
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.ops_config import OpsConfig
from app.schemas.common import ErrorCode, ErrorResponse, SuccessResponse
from app.schemas.incidents import AlertmanagerAlert, AlertmanagerWebhook, WebhookResult
from app.services import incidents as svc

logger = get_logger(__name__)

router = APIRouter(tags=["ops-alerts"])

MAX_BODY_BYTES = 1_000_000
_TARGET_LABELS = ("instance", "job", "provider", "queue", "datname", "mountpoint")
_SEVERITY_LABELS = {
    "critical": "critical",
    "page": "critical",
    "high": "high",
    "error": "high",
    "warning": "medium",
    "medium": "medium",
    "info": "low",
    "low": "low",
}
_MAX_LABELS = 50
_MAX_LABEL_VALUE = 500
# Alertmanager 對 firing 告警送的 endsAt 是 0001-01-01，視為沒有
_EPOCH = datetime(1971, 1, 1, tzinfo=UTC)


def _unauthorized(message: str = "告警 webhook 認證失敗") -> AppError:
    return AppError(401, ErrorCode.UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"})


def _check_token(request: Request) -> None:
    config: OpsConfig = request.app.state.ops_config
    expected = config.webhook_token_value
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if expected is None:
        logger.warning("alert_webhook_rejected", reason="token_not_configured")
        raise _unauthorized("告警 webhook 未設定共享密鑰（OPS_ALERT_WEBHOOK_TOKEN）")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode(), expected.encode()
    ):
        logger.warning("alert_webhook_rejected", reason="invalid_token")
        raise _unauthorized()


def _clean_labels(values: dict[str, str]) -> dict[str, str]:
    items = sorted(values.items())[:_MAX_LABELS]
    return {str(k)[:100]: str(v)[:_MAX_LABEL_VALUE] for k, v in items}


def _target(labels: dict[str, str]) -> str:
    if labels.get("target"):
        return labels["target"]
    return "/".join(labels[key] for key in _TARGET_LABELS if labels.get(key))


def _application_id(labels: dict[str, str]) -> uuid.UUID | None:
    try:
        return uuid.UUID(labels["application_id"]) if labels.get("application_id") else None
    except ValueError:
        return None


def _time(value: datetime | None) -> datetime | None:
    if value is None or value < _EPOCH:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def signal_from_alert(alert: AlertmanagerAlert) -> svc.IncidentSignal:
    labels = _clean_labels(alert.labels)
    annotations = _clean_labels(alert.annotations)
    rule_code = labels.get("rule_code") or labels.get("alertname") or "unknown_alert"
    starts_at = _time(alert.starts_at)
    details: dict[str, Any] = {"labels": labels, "annotations": annotations}
    if alert.generator_url:
        details["generator_url"] = alert.generator_url[:_MAX_LABEL_VALUE]
    if alert.fingerprint:
        details["alertmanager_fingerprint"] = alert.fingerprint[:100]
    return svc.IncidentSignal(
        rule_code=rule_code,
        target=_target(labels),
        source="alertmanager",
        title=annotations.get("summary"),
        summary=annotations.get("description"),
        severity=_SEVERITY_LABELS.get(labels.get("severity", "").lower()),
        service=labels.get("service") or labels.get("job"),
        application_id=_application_id(labels),
        occurrence_key=None if starts_at is None else starts_at.isoformat(),
        details=details,
        observed_at=datetime.now(UTC),
    )


@router.post(
    "/ops/alerts/webhook",
    response_model=SuccessResponse[WebhookResult],
    responses={code: {"model": ErrorResponse} for code in (401, 413, 422)},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": AlertmanagerWebhook.model_json_schema()}},
        }
    },
)
async def alertmanager_webhook(request: Request) -> SuccessResponse[WebhookResult]:
    """Alertmanager 專用：建立、合併異常紀錄或標記來源已恢復（Bearer 共享密鑰）。"""
    _check_token(request)
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise AppError(413, ErrorCode.VALIDATION_ERROR, "告警內容超過 1 MB")
    try:
        payload = AlertmanagerWebhook.model_validate_json(body)
    except ValidationError as exc:
        details = [
            {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
            for e in exc.errors()
        ]
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, "請求資料驗證失敗", details=details
        ) from None

    counts = {"created": 0, "merged": 0, "repeated": 0, "recovered": 0, "ignored": 0}
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    redis = request.app.state.redis.client
    for alert in payload.alerts:
        # 每則告警各自一個交易：一則失敗不影響其他則，也不會長時間鎖住多個指紋
        async with factory() as session:
            signal = signal_from_alert(alert)
            if alert.status == "firing":
                outcome = await svc.report_incident(session, signal)
                counts[outcome.outcome] += 1
                events = outcome.events
            else:
                recovered = await svc.mark_recovered(
                    session,
                    signal.rule_code,
                    signal.target,
                    recovered_at=_time(alert.ends_at) or datetime.now(UTC),
                )
                counts["recovered" if recovered else "ignored"] += 1
                events = [] if recovered is None else [recovered]
            await session.commit()
            await svc.publish_events(redis, events)
    if counts["created"]:
        # 新異常：A12 啟用時立刻排自動診斷（#57）；失敗只記日誌，worker 掃描會補上
        from app.api.v1.ops_maintenance import schedule_after_webhook

        await schedule_after_webhook(request.app)
    logger.info("alert_webhook_processed", received=len(payload.alerts), **counts)
    return SuccessResponse(data=WebhookResult(received=len(payload.alerts), **counts))
