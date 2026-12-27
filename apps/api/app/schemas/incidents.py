"""維運中心的回應與請求格式：異常紀錄、告警規則、靜音時段、系統監控彙總、平台內通知（#48）。

前端型別在 `packages/shared-types/src/incidents.ts`，兩邊要一起改。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Severity = Literal["critical", "high", "medium", "low"]
IncidentStatus = Literal[
    "open",
    "acknowledged",
    "diagnosing",
    "auto_fixing",
    "waiting_human",
    "resolved",
    "false_positive",
]
IncidentSource = Literal["alertmanager", "internal"]
IncidentEventType = Literal["alert", "diagnosis", "action", "verification", "note", "status_change"]
IncidentActor = Literal["system", "agent", "user"]
StreamEventType = Literal["incident.created", "incident.updated", "incident.action"]
RuleSource = Literal["prometheus", "internal"]

NOTE_MAX = 2000


# ---- 異常紀錄 ----


class IncidentItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rule_code: str = Field(
        description="告警規則代碼（Alertmanager 告警沒有對應規則時是 alertname）"
    )
    target: str = Field(description="目標（服務、佇列、掛載點…）；指紋＝規則代碼＋目標")
    fingerprint: str
    severity: Severity
    status: IncidentStatus
    source: IncidentSource
    service: str | None
    application_id: uuid.UUID | None
    title: str
    summary: str | None
    first_seen: datetime
    last_seen: datetime
    resolved_at: datetime | None = Field(description="關閉時間（resolved 或 false_positive）")
    source_recovered_at: datetime | None = Field(
        description="來源回報已恢復的時間（Alertmanager resolved）；不代表異常已關閉"
    )
    occurrence_count: int
    assigned_to: uuid.UUID | None


class MaintenanceInfo(BaseModel):
    agent_enabled: bool = Field(description="A12 Maintenance Agent 是否啟用（停用時沒有自動診斷）")
    auto_remediation_enabled: bool = Field(
        description="自動修復總開關；false＝Agent 只診斷不動手（人工按的修復不受影響）"
    )


class IncidentDetail(IncidentItem):
    diagnosis: dict[str, Any] | None = Field(
        description=(
            "Maintenance Agent 的診斷報告（#57）：version、status（completed／incomplete）、"
            "task_id、"
            "diagnosis（category、root_cause、evidence[]、impact、confidence、summary）、decision、"
            "needs_data_reason、recommended_actions[]、executed_actions[]、auto_remediation、"
            "incomplete_reason"
        )
    )
    diagnosis_task_id: uuid.UUID | None = Field(
        default=None, description="最近一次 Maintenance Agent 診斷任務（/agents/tasks/{id}）"
    )
    maintenance: MaintenanceInfo | None = Field(
        default=None, description="只有 GET /ops/incidents/{id} 會帶"
    )
    allowed_transitions: list[IncidentStatus] = Field(description="目前狀態可以轉成哪些狀態")
    created_at: datetime
    updated_at: datetime


class IncidentEventItem(BaseModel):
    id: int = Field(description="事件 id，也是 SSE 的 event id")
    incident_id: uuid.UUID
    event_type: StreamEventType = Field(description="SSE 事件型別")
    type: IncidentEventType
    actor: IncidentActor
    actor_user_id: uuid.UUID | None
    task_id: uuid.UUID | None
    payload: dict[str, Any] = Field(
        description="`kind` 細分事件（created、merged、status_change…）"
    )
    created_at: datetime


class NoteRequest(BaseModel):
    note: str = Field(min_length=1, max_length=NOTE_MAX)


class TransitionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=NOTE_MAX)


class AssignRequest(BaseModel):
    assignee_id: uuid.UUID | None = Field(description="null＝取消指派")
    note: str | None = Field(default=None, max_length=NOTE_MAX)


# ---- Alertmanager webhook ----


class AlertmanagerAlert(BaseModel):
    """Alertmanager webhook（version 4）的一則告警；未用到的欄位忽略。"""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    status: Literal["firing", "resolved"]
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime | None = Field(default=None, alias="startsAt")
    ends_at: datetime | None = Field(default=None, alias="endsAt")
    generator_url: str | None = Field(default=None, alias="generatorURL")
    fingerprint: str | None = None


class AlertmanagerWebhook(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: str | None = None
    status: str | None = None
    receiver: str | None = None
    alerts: list[AlertmanagerAlert] = Field(default_factory=list, max_length=1000)


class WebhookResult(BaseModel):
    received: int
    created: int
    merged: int
    repeated: int = Field(description="同一次觸發的重複通知（只更新 last_seen）")
    recovered: int = Field(description="標記來源已恢復（不關閉異常）")
    ignored: int = Field(description="規則停用，或 resolved 但沒有未關閉的異常")


# ---- 告警規則與靜音時段 ----


class ThresholdSpecItem(BaseModel):
    key: str
    label: str
    unit: str
    default: float
    minimum: float
    maximum: float
    integer: bool


class SilenceItem(BaseModel):
    id: uuid.UUID
    rule_code: str
    starts_at: datetime
    ends_at: datetime
    reason: str
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    active: bool = Field(description="現在是否在靜音時段內")


class AlertRuleItem(BaseModel):
    code: str
    name: str
    description: str
    source: RuleSource = Field(description="prometheus：Prometheus 評估；internal：平台內部事件")
    severity: Severity
    enabled: bool
    thresholds: dict[str, float] = Field(description="目前生效的閾值（含預設值）")
    threshold_specs: list[ThresholdSpecItem]
    silences: list[SilenceItem] = Field(description="尚未結束的靜音時段")
    updated_by: uuid.UUID | None
    updated_at: datetime


class AlertRulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thresholds: dict[str, Any] | None = Field(default=None, description="只需給要改的閾值")
    severity: Severity | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> AlertRulePatch:
        if self.thresholds is None and self.severity is None:
            raise ValueError("至少要提供 thresholds 或 severity")
        return self


class AlertRuleChange(BaseModel):
    rule: AlertRuleItem
    rules_sync: Literal["queued", "failed", "not_needed"] = Field(
        description="Prometheus 規則檔重新產生：queued（已交給 worker）、failed（佇列不可用，"
        "worker 的定期同步會補上）、not_needed（內部事件規則，不經 Prometheus）"
    )


class SilenceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_code: str = Field(min_length=1, max_length=100)
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(min_length=1, max_length=500)


class SilencePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: datetime | None = None
    ends_at: datetime | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=500)


# ---- 系統監控彙總 ----


class MonitoringSource(BaseModel):
    available: bool
    error: str | None = None


class ServiceHealth(BaseModel):
    name: str = Field(description="Prometheus job 名稱（api、worker、postgres、redis、node…）")
    status: Literal["up", "down", "degraded"]
    instances_up: int
    instances_total: int


class DependencyHealth(BaseModel):
    name: str = Field(description="api 自己檢查的依賴（database、redis），不經 Prometheus")
    status: Literal["ok", "error"]
    latency_ms: float | None


class HttpSummary(BaseModel):
    requests_24h: float | None
    error_ratio_24h: float | None = Field(description="5xx 比例（%）")
    p95_ms_24h: float | None


class QueueStatus(BaseModel):
    name: str
    length: int | None


class GatewayStatus(BaseModel):
    provider: str
    configured: bool
    circuit_open: bool
    circuit_open_seconds: int


class DiskUsage(BaseModel):
    instance: str
    mountpoint: str
    usage_percent: float


class BackupSummary(BaseModel):
    id: str
    kind: str
    status: str
    started_at: datetime | None
    finished_at: datetime
    size_bytes: int | None
    error: str | None


class IncidentCounts(BaseModel):
    open_total: int
    by_severity: dict[str, int]


class OverviewLinks(BaseModel):
    grafana: str | None


class OpsOverview(BaseModel):
    generated_at: datetime
    prometheus: MonitoringSource
    alertmanager: MonitoringSource
    active_alerts: int | None = Field(description="Alertmanager 目前觸發中的告警數")
    services: list[ServiceHealth]
    dependencies: list[DependencyHealth]
    http: HttpSummary
    queues: list[QueueStatus]
    ai_gateway: list[GatewayStatus]
    disks: list[DiskUsage]
    last_backup: BackupSummary | None
    incidents: IncidentCounts
    links: OverviewLinks


# ---- 平台內通知 ----


class NotificationItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category: str
    severity: Severity | None
    title: str
    body: str | None
    resource_type: str | None
    resource_id: str | None
    link: str | None
    read_at: datetime | None
    created_at: datetime


class ReadAllResult(BaseModel):
    updated: int = Field(description="這次標成已讀的筆數")


# ---- Maintenance Agent 與白名單修復（#57）----

RemediationStatus = Literal[
    "running", "succeeded", "verification_failed", "failed", "refused", "precheck_failed"
]
RemediationTargetType = Literal[
    "agent_task", "queue", "attachment_temp", "code_service", "test_environment"
]
NotifySeverity = Literal["critical", "high", "medium", "low"]
NotifyChannel = Literal["in_app", "teams", "email"]
HOURLY_LIMIT_MIN = 1
HOURLY_LIMIT_MAX = 20


class DiagnoseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(
        default=None, max_length=NOTE_MAX, description="給 Agent 的補充資訊（重新診斷時）"
    )


class DiagnoseResult(BaseModel):
    task_id: uuid.UUID
    incident: IncidentDetail


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_code: str = Field(min_length=1, max_length=100, description="白名單動作代碼")
    target: str | None = Field(
        default=None, max_length=255, description="動作目標；省略時由異常紀錄推導"
    )
    note: str | None = Field(default=None, max_length=NOTE_MAX, description="執行原因（寫進稽核）")


class RemediationActionItem(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    action_code: str
    action_name: str
    target: str
    status: RemediationStatus
    triggered_by: Literal["agent", "user"]
    triggered_by_user_id: uuid.UUID | None
    task_id: uuid.UUID | None
    reason: str | None
    precheck: dict[str, Any] | None = Field(description="動作前驗證")
    result: dict[str, Any] | None = Field(description="執行摘要")
    verification: dict[str, Any] | None = Field(description="動作後驗證")
    error: str | None
    started_at: datetime
    finished_at: datetime | None
    audit_log_id: uuid.UUID | None


class ActionResult(BaseModel):
    action: RemediationActionItem
    incident: IncidentDetail


class RemediationActionSetting(BaseModel):
    code: str
    name: str
    description: str
    target_type: RemediationTargetType
    enabled: bool
    hourly_limit: int | None = Field(description="null＝沿用 hourly_limit_default")
    effective_hourly_limit: int


class MaintenanceAgentInfo(BaseModel):
    code: Literal["A12"] = "A12"
    status: Literal["enabled", "disabled"]
    implemented: bool


class ObservationSettingData(BaseModel):
    minutes: int = Field(description="正式發布成功後的觀察期（分鐘）；0＝不觀察")
    failure_threshold: int = Field(description="健康檢查連續失敗幾次就自動回復（或開異常）")


class NotificationRoutingData(BaseModel):
    severities: dict[NotifySeverity, list[NotifyChannel]] = Field(
        description="嚴重度 → 通知管道（in_app 平台內、teams、email）"
    )
    teams_connection_id: uuid.UUID | None = Field(description="Teams 用的 teams_webhook 連線")
    email_connection_id: uuid.UUID | None = Field(description="Email 用的 smtp 連線")


class OpsSettingsData(BaseModel):
    auto_remediation_enabled: bool = Field(description="false＝暫停自動修復：Agent 只診斷不動手")
    hourly_limit_default: int = Field(description="同一目標一小時內最多修復幾次的預設")
    actions: list[RemediationActionSetting] = Field(
        description="白名單動作（固定在程式碼，只能啟用／停用與調上限）"
    )
    maintenance_agent: MaintenanceAgentInfo
    observation: ObservationSettingData = Field(description="正式發布後的觀察期（P7-h #60）")
    notification_routing: NotificationRoutingData = Field(
        description="異常嚴重度對應的通知管道（P7-h #60）"
    )
    updated_at: datetime | None
    updated_by: uuid.UUID | None


class ActionSettingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    hourly_limit: int | None = Field(default=None, ge=HOURLY_LIMIT_MIN, le=HOURLY_LIMIT_MAX)


class ObservationPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minutes: int | None = Field(default=None, ge=0, le=1440, description="0＝不觀察")
    failure_threshold: int | None = Field(default=None, ge=1, le=20)


class NotificationRoutingPatch(BaseModel):
    """只改有給的鍵；連線 ID 給 null＝取消指定（那個管道不送）。"""

    model_config = ConfigDict(extra="forbid")

    severities: dict[NotifySeverity, list[NotifyChannel]] | None = None
    teams_connection_id: uuid.UUID | None = None
    email_connection_id: uuid.UUID | None = None


class OpsSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_remediation_enabled: bool | None = None
    hourly_limit_default: int | None = Field(default=None, ge=HOURLY_LIMIT_MIN, le=HOURLY_LIMIT_MAX)
    actions: dict[str, ActionSettingPatch] | None = Field(
        default=None, description="{代碼: {enabled, hourly_limit}}；不在白名單的代碼回 400"
    )
    observation: ObservationPatch | None = Field(default=None, description="觀察期（P7-h #60）")
    notification_routing: NotificationRoutingPatch | None = Field(
        default=None, description="異常通知路由（P7-h #60）"
    )

    @model_validator(mode="after")
    def _not_empty(self) -> OpsSettingsUpdate:
        if (
            self.auto_remediation_enabled is None
            and self.hourly_limit_default is None
            and not self.actions
            and not (self.observation and self.observation.model_fields_set)
            and not (self.notification_routing and self.notification_routing.model_fields_set)
        ):
            raise ValueError("至少要提供一個要改的設定")
        return self
