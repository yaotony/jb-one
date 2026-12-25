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
  open: ["acknowledged", "false_positive"],
  acknowledged: ["diagnosing", "waiting_human", "false_positive"],
  diagnosing: ["auto_fixing", "waiting_human", "false_positive"],
  auto_fixing: ["resolved", "waiting_human", "false_positive"],
  waiting_human: ["resolved", "false_positive"],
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

/** GET /ops/incidents/{id}。 */
export interface IncidentDetail extends IncidentItem {
  /** Maintenance Agent 的診斷（P7-d） */
  diagnosis: Record<string, unknown> | null;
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
