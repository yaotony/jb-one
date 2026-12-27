/**
 * 維運中心：異常紀錄、告警規則、靜音時段、系統監控彙總、平台內通知、SSE 事件（P7-c，#48）。
 * 後端對應：apps/api/app/schemas/incidents.py、apps/api/app/services/incidents.py（SSE payload）。
 * 端點：`/api/v1/ops/incidents*`、`/api/v1/ops/alert-rules*`、`/api/v1/ops/silences*`、
 * `/api/v1/ops/overview`、`/api/v1/ops/events/ticket`、`/api/v1/notifications*`。
 */

export type IncidentSeverity = "critical" | "high" | "medium" | "low";

/** 狀態機（後端 `TRANSITIONS`）：非法轉換回 409。 */
export type IncidentStatus =
  | "open"
  | "acknowledged"
  | "diagnosing"
  | "auto_fixing"
  | "waiting_human"
  | "resolved"
  | "false_positive";

/** 各狀態可以轉成哪些狀態（與後端 `app/services/incidents.py` 的 `TRANSITIONS` 一致）。 */
export const INCIDENT_TRANSITIONS: Record<IncidentStatus, readonly IncidentStatus[]> = {
  open: ["acknowledged", "diagnosing", "false_positive"],
  acknowledged: ["diagnosing", "auto_fixing", "waiting_human", "false_positive"],
  diagnosing: ["auto_fixing", "waiting_human", "false_positive"],
  auto_fixing: ["resolved", "waiting_human", "false_positive"],
  waiting_human: ["diagnosing", "auto_fixing", "resolved", "false_positive"],
  resolved: ["false_positive"],
  false_positive: [],
};

export type IncidentSource = "alertmanager" | "internal";

export interface IncidentItem {
  id: string;
  /** 告警規則代碼；Alertmanager 告警沒有對應規則時是 alertname */
  rule_code: string;
  /** 目標（服務、佇列、掛載點…）；指紋＝規則代碼＋目標 */
  target: string;
  fingerprint: string;
  severity: IncidentSeverity;
  status: IncidentStatus;
  source: IncidentSource;
  service: string | null;
  application_id: string | null;
  title: string;
  summary: string | null;
  first_seen: string;
  last_seen: string;
  /** 關閉時間（resolved 或 false_positive） */
  resolved_at: string | null;
  /** 來源回報已恢復（Alertmanager resolved）；不代表異常已關閉 */
  source_recovered_at: string | null;
  occurrence_count: number;
  assigned_to: string | null;
}

// ---- Maintenance Agent（A12，#57）：診斷與白名單修復 ----

/** 診斷分類：平台／應用／資料／外部。 */
export type DiagnosisCategory = "platform" | "application" | "data" | "external";
/** 處置決定：白名單修復／建議人工處置／需要看實際資料。 */
export type MaintenanceDecision = "remediate" | "manual" | "needs_data";
export type EvidenceSource = "logs" | "metrics" | "tasks" | "deployments" | "incident";

export interface DiagnosisEvidence {
  source: EvidenceSource;
  detail: string;
}

export interface DiagnosisConclusion {
  category: DiagnosisCategory;
  root_cause: string;
  evidence: DiagnosisEvidence[];
  impact: string;
  /** 0～1 */
  confidence: number;
  summary: string;
}

export interface RecommendedAction {
  action_code: string | null;
  target: string | null;
  reason: string;
  manual_steps: string[];
}

export type RemediationStatus =
  | "running"
  | "succeeded"
  | "verification_failed"
  | "failed"
  | "refused"
  | "precheck_failed";

export type RemediationTrigger = "agent" | "user";

export interface ExecutedAction {
  remediation_id: string;
  action_code: string;
  target: string;
  status: RemediationStatus;
  triggered_by: RemediationTrigger;
  summary: string;
  finished_at: string | null;
}

/** `incidents.diagnosis`（A12 寫入）。 */
export interface IncidentDiagnosis {
  version: 1;
  /** incomplete＝診斷未完成（逾時、預算用完、取消、錯誤） */
  status: "completed" | "incomplete";
  /** 診斷任務（/agents/tasks/{task_id}） */
  task_id: string | null;
  updated_at: string;
  /** incomplete 時可能是 null */
  diagnosis: DiagnosisConclusion | null;
  decision: MaintenanceDecision | null;
  needs_data_reason: string | null;
  recommended_actions: RecommendedAction[];
  executed_actions: ExecutedAction[];
  /** paused＝總開關關閉，只診斷不動手 */
  auto_remediation: "executed" | "paused" | "not_applicable" | null;
  incomplete_reason: string | null;
}

/** 一次白名單修復（`/ops/incidents/{id}/actions`）。 */
export interface RemediationActionItem {
  id: string;
  incident_id: string;
  action_code: string;
  action_name: string;
  target: string;
  status: RemediationStatus;
  triggered_by: RemediationTrigger;
  triggered_by_user_id: string | null;
  task_id: string | null;
  reason: string | null;
  precheck: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  verification: Record<string, unknown> | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
  audit_log_id: string | null;
}

/** POST /ops/incidents/{id}/diagnose 的 body。409＝A12 未啟用、已在診斷中或已關閉。 */
export interface IncidentDiagnoseRequest {
  note?: string | null;
}

/** POST /ops/incidents/{id}/diagnose 的回應（202）。 */
export interface IncidentDiagnoseResult {
  task_id: string;
  incident: IncidentDetail;
}

/** POST /ops/incidents/{id}/actions 的 body；非白名單代碼回 400。 */
export interface IncidentActionRequest {
  action_code: string;
  target?: string | null;
  note?: string | null;
}

/** POST /ops/incidents/{id}/actions 的回應；依 `action.status` 判斷結果。 */
export interface IncidentActionResult {
  action: RemediationActionItem;
  incident: IncidentDetail;
}

/** GET /ops/incidents/{id}。 */
export interface IncidentDetail extends IncidentItem {
  /** Maintenance Agent 的診斷；沒有診斷過是 null */
  diagnosis: IncidentDiagnosis | null;
  /** 最近一次診斷任務 */
  diagnosis_task_id: string | null;
  /** 只有 GET /ops/incidents/{id} 會帶，其他回應可能是 null */
  maintenance: { agent_enabled: boolean; auto_remediation_enabled: boolean } | null;
  allowed_transitions: IncidentStatus[];
  created_at: string;
  updated_at: string;
}

export type IncidentEventType = "alert" | "diagnosis" | "action" | "verification" | "note" | "status_change";
export type IncidentActor = "system" | "agent" | "user";
export type IncidentStreamEventType = "incident.created" | "incident.updated" | "incident.action";

/**
 * 事件的細分類（`payload.kind`）。SSE 型別：created → incident.created；
 * merged／recovered／status_change／assigned → incident.updated；其餘 → incident.action。
 */
export type IncidentEventKind =
  | "created"
  | "merged"
  | "recovered"
  | "status_change"
  | "assigned"
  | "note"
  | "notified"
  | "silenced"
  | (string & {});

/** GET /ops/incidents/{id}/events 的一筆（時間軸）。 */
export interface IncidentEvent {
  /** 也是 SSE 的 event id（Last-Event-ID） */
  id: number;
  incident_id: string;
  event_type: IncidentStreamEventType;
  type: IncidentEventType;
  actor: IncidentActor;
  actor_user_id: string | null;
  task_id: string | null;
  payload: { kind: IncidentEventKind } & Record<string, unknown>;
  created_at: string;
}

/** SSE `GET /ops/incidents/events` 的 data：事件＋當下的異常摘要。 */
export interface IncidentStreamEvent extends IncidentEvent {
  incident: Pick<
    IncidentItem,
    | "id"
    | "rule_code"
    | "title"
    | "severity"
    | "status"
    | "service"
    | "application_id"
    | "occurrence_count"
    | "last_seen"
    | "assigned_to"
    | "source_recovered_at"
  >;
}

/** POST /ops/incidents/{id}/acknowledge、/escalate、/resolve、/false-positive 的 body（可省略）。 */
export interface IncidentTransitionRequest {
  note?: string | null;
}

/** POST /ops/incidents/{id}/assign。 */
export interface IncidentAssignRequest {
  /** null＝取消指派；對象需有 ops.incidents.manage */
  assignee_id: string | null;
  note?: string | null;
}

/** POST /ops/incidents/{id}/notes。 */
export interface IncidentNoteRequest {
  note: string;
}

/** POST /ops/alerts/webhook 的回應（Alertmanager 專用）。 */
export interface AlertWebhookResult {
  received: number;
  created: number;
  merged: number;
  repeated: number;
  recovered: number;
  ignored: number;
}

// ---- 告警規則與靜音時段 ----

export type AlertRuleSource = "prometheus" | "internal";

export interface AlertThresholdSpec {
  key: string;
  label: string;
  unit: string;
  default: number;
  minimum: number;
  maximum: number;
  integer: boolean;
}

export interface AlertSilence {
  id: string;
  rule_code: string;
  starts_at: string;
  ends_at: string;
  reason: string;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  /** 現在是否在靜音時段內 */
  active: boolean;
}

/** GET /ops/alert-rules 的一筆。 */
export interface AlertRule {
  code: string;
  name: string;
  description: string;
  source: AlertRuleSource;
  severity: IncidentSeverity;
  enabled: boolean;
  /** 目前生效的閾值（含預設值） */
  thresholds: Record<string, number>;
  threshold_specs: AlertThresholdSpec[];
  /** 尚未結束的靜音時段 */
  silences: AlertSilence[];
  updated_by: string | null;
  updated_at: string;
}

/** PATCH /ops/alert-rules/{code}（至少一個欄位）。 */
export interface AlertRulePatch {
  thresholds?: Record<string, number>;
  severity?: IncidentSeverity;
}

/** PATCH、enable、disable 的回應。 */
export interface AlertRuleChange {
  rule: AlertRule;
  /** queued：已交給 worker 重新產生規則檔；failed：佇列不可用（定期同步會補上）；not_needed：沒有變更或內部事件規則 */
  rules_sync: "queued" | "failed" | "not_needed";
}

/** POST /ops/silences。 */
export interface AlertSilenceCreate {
  rule_code: string;
  starts_at: string;
  ends_at: string;
  reason: string;
}

/** PATCH /ops/silences/{id}。 */
export interface AlertSilencePatch {
  starts_at?: string;
  ends_at?: string;
  reason?: string;
}

// ---- 系統監控彙總（GET /ops/overview） ----

export interface MonitoringSourceStatus {
  available: boolean;
  error: string | null;
}

export interface ServiceHealth {
  /** Prometheus job（api、worker、postgres、redis、node…） */
  name: string;
  status: "up" | "down" | "degraded";
  instances_up: number;
  instances_total: number;
}

export interface OpsOverview {
  generated_at: string;
  prometheus: MonitoringSourceStatus;
  alertmanager: MonitoringSourceStatus;
  /** Alertmanager 目前觸發中的告警數；查不到時 null */
  active_alerts: number | null;
  services: ServiceHealth[];
  /** api 自己檢查的依賴（不經 Prometheus） */
  dependencies: { name: string; status: "ok" | "error"; latency_ms: number | null }[];
  http: { requests_24h: number | null; error_ratio_24h: number | null; p95_ms_24h: number | null };
  queues: { name: string; length: number | null }[];
  ai_gateway: { provider: string; configured: boolean; circuit_open: boolean; circuit_open_seconds: number }[];
  disks: { instance: string; mountpoint: string; usage_percent: number }[];
  last_backup: {
    id: string;
    kind: string;
    status: string;
    started_at: string | null;
    finished_at: string;
    size_bytes: number | null;
    error: string | null;
  } | null;
  incidents: { open_total: number; by_severity: Record<IncidentSeverity, number> };
  links: { grafana: string | null };
}

// ---- 平台內通知（GET /notifications） ----

export interface PlatformNotification {
  id: string;
  /** 目前只有 incident */
  category: string;
  severity: IncidentSeverity | null;
  title: string;
  body: string | null;
  resource_type: string | null;
  resource_id: string | null;
  /** 前端路由，例如 /ops/incidents/{id} */
  link: string | null;
  read_at: string | null;
  created_at: string;
}

// ---- 維運設定（GET／PUT /ops/settings，#57） ----

export type RemediationTargetType =
  | "agent_task"
  | "queue"
  | "attachment_temp"
  | "code_service"
  | "test_environment";

export interface RemediationActionSetting {
  code: string;
  name: string;
  description: string;
  target_type: RemediationTargetType;
  enabled: boolean;
  /** null＝沿用預設 */
  hourly_limit: number | null;
  effective_hourly_limit: number;
}

export type NotifyChannel = "in_app" | "teams" | "email";
export type NotifySeverity = "critical" | "high" | "medium" | "low";

export interface ObservationSetting {
  /** 正式發布成功後的觀察期分鐘數；0＝不觀察（0～1440） */
  minutes: number;
  /** 健康檢查連續失敗幾次就自動回復（或開異常）（1～20） */
  failure_threshold: number;
}

export interface NotificationRouting {
  /** 每個嚴重度要送的管道 */
  severities: Record<NotifySeverity, NotifyChannel[]>;
  /** 必須是 `teams_webhook` 連線；null＝不送 Teams */
  teams_connection_id: string | null;
  /** 必須是 `smtp` 連線；null＝不送 Email */
  email_connection_id: string | null;
}

export interface OpsSettings {
  /** false＝「暫停自動修復」：Agent 只診斷不動手（人工按仍可執行） */
  auto_remediation_enabled: boolean;
  /** 1～20；同一目標一小時內最多修復次數的預設 */
  hourly_limit_default: number;
  /** 白名單固定在程式碼，只能啟用／停用與調上限，不能新增 */
  actions: RemediationActionSetting[];
  observation: ObservationSetting;
  notification_routing: NotificationRouting;
  maintenance_agent: { code: "A12"; status: "enabled" | "disabled"; implemented: boolean };
  updated_at: string | null;
  updated_by: string | null;
}

export interface OpsSettingsUpdate {
  auto_remediation_enabled?: boolean;
  hourly_limit_default?: number;
  actions?: Record<string, { enabled?: boolean; hourly_limit?: number | null }>;
  observation?: Partial<ObservationSetting>;
  notification_routing?: Partial<Omit<NotificationRouting, "severities">> & {
    severities?: Partial<Record<NotifySeverity, NotifyChannel[]>>;
  };
}
