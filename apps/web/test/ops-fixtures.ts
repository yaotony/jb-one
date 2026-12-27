import type {
  AlertRule,
  AlertSilence,
  IncidentDetail,
  IncidentDiagnosis,
  IncidentEvent,
  IncidentItem,
  IncidentStreamEvent,
  OpsOverview,
  OpsReportDetail,
  OpsReportItem,
  OpsSettings,
  RemediationActionItem,
} from "@jb-one/shared-types";
import { INCIDENT_TRANSITIONS } from "@jb-one/shared-types";

export const ME_ID = "u-me";

export const incident = (over: Partial<IncidentItem> = {}): IncidentItem => ({
  id: "inc-1",
  rule_code: "api_5xx_ratio",
  target: "api",
  fingerprint: "api_5xx_ratio:api",
  severity: "high",
  status: "open",
  source: "alertmanager",
  service: "api",
  application_id: null,
  title: "API 5xx 比例過高",
  summary: "最近 5 分鐘 5xx 比例 4.2%",
  first_seen: "2026-12-25T01:00:00Z",
  last_seen: "2026-12-25T01:30:00Z",
  resolved_at: null,
  source_recovered_at: null,
  occurrence_count: 3,
  assigned_to: null,
  ...over,
});

export const incidentDetail = (over: Partial<IncidentDetail> = {}): IncidentDetail => {
  const base = incident(over);
  return {
    ...base,
    diagnosis: null,
    diagnosis_task_id: null,
    maintenance: null,
    allowed_transitions: [...INCIDENT_TRANSITIONS[base.status]],
    created_at: base.first_seen,
    updated_at: base.last_seen,
    ...over,
  };
};

let eventSeq = 0;
export const incidentEvent = (over: Partial<IncidentEvent> = {}): IncidentEvent => {
  eventSeq += 1;
  return {
    id: eventSeq,
    incident_id: "inc-1",
    event_type: "incident.created",
    type: "alert",
    actor: "system",
    actor_user_id: null,
    task_id: null,
    payload: { kind: "created", rule_code: "api_5xx_ratio" },
    created_at: "2026-12-25T01:00:00Z",
    ...over,
  };
};

export const streamEvent = (over: Partial<IncidentEvent> = {}, status: IncidentItem["status"] = "acknowledged"): IncidentStreamEvent => {
  const event = incidentEvent(over);
  return {
    ...event,
    incident: {
      id: event.incident_id,
      rule_code: "api_5xx_ratio",
      title: "API 5xx 比例過高",
      severity: "high",
      status,
      service: "api",
      application_id: null,
      occurrence_count: 3,
      last_seen: event.created_at,
      assigned_to: null,
      source_recovered_at: null,
    },
  };
};

export const overview = (over: Partial<OpsOverview> = {}): OpsOverview => ({
  generated_at: "2026-12-25T02:00:00Z",
  prometheus: { available: true, error: null },
  alertmanager: { available: true, error: null },
  active_alerts: 1,
  services: [
    { name: "api", status: "up", instances_up: 1, instances_total: 1 },
    { name: "worker", status: "degraded", instances_up: 1, instances_total: 2 },
    { name: "redis", status: "down", instances_up: 0, instances_total: 1 },
  ],
  dependencies: [
    { name: "database", status: "ok", latency_ms: 2.5 },
    { name: "redis", status: "error", latency_ms: null },
  ],
  http: { requests_24h: 120000, error_ratio_24h: 0.35, p95_ms_24h: 312.4 },
  queues: [
    { name: "agents", length: 4 },
    { name: "ops", length: 0 },
  ],
  ai_gateway: [
    { provider: "anthropic", configured: true, circuit_open: false, circuit_open_seconds: 0 },
    { provider: "openai", configured: true, circuit_open: true, circuit_open_seconds: 42 },
  ],
  disks: [{ instance: "node:9100", mountpoint: "/", usage_percent: 91.5 }],
  last_backup: {
    id: "b-1",
    kind: "postgres",
    status: "succeeded",
    started_at: "2026-12-25T00:00:00Z",
    finished_at: "2026-12-25T00:03:00Z",
    size_bytes: 5 * 1024 * 1024,
    error: null,
  },
  incidents: { open_total: 2, by_severity: { critical: 1, high: 1, medium: 0, low: 0 } },
  links: { grafana: "http://grafana.test" },
  ...over,
});

export const silence = (over: Partial<AlertSilence> = {}): AlertSilence => ({
  id: "s-1",
  rule_code: "api_5xx_ratio",
  starts_at: "2026-12-26T01:00:00Z",
  ends_at: "2026-12-26T03:00:00Z",
  reason: "排程維護",
  created_by: ME_ID,
  created_at: "2026-12-25T00:00:00Z",
  updated_at: "2026-12-25T00:00:00Z",
  active: false,
  ...over,
});

export const rule = (over: Partial<AlertRule> = {}): AlertRule => ({
  code: "api_5xx_ratio",
  name: "API 5xx 比例",
  description: "5xx 比例超過閾值",
  source: "prometheus",
  severity: "high",
  enabled: true,
  thresholds: { ratio_percent: 2 },
  threshold_specs: [
    { key: "ratio_percent", label: "5xx 比例", unit: "%", default: 2, minimum: 0.1, maximum: 100, integer: false },
  ],
  silences: [],
  updated_by: null,
  updated_at: "2026-12-20T00:00:00Z",
  ...over,
});

export const diagnosisConclusion = (over: Partial<IncidentDiagnosis["diagnosis"] & object> = {}) => ({
  category: "platform" as const,
  root_cause: "Worker 佇列卡住，訊息過期未清",
  evidence: [
    { source: "logs" as const, detail: "worker 連續 5 次逾時" },
    { source: "metrics" as const, detail: "佇列長度 > 500" },
  ],
  impact: "AI 任務延遲，影響所有專案",
  confidence: 0.82,
  summary: "佇列堆積造成任務逾時",
  ...over,
});

export const diagnosis = (over: Partial<IncidentDiagnosis> = {}): IncidentDiagnosis => ({
  version: 1,
  status: "completed",
  task_id: "task-diag-1",
  updated_at: "2026-12-25T01:40:00Z",
  diagnosis: diagnosisConclusion(),
  decision: "remediate",
  needs_data_reason: null,
  recommended_actions: [
    { action_code: "purge_expired_queue", target: "agents", reason: "清掉過期訊息即可恢復", manual_steps: [] },
  ],
  executed_actions: [],
  auto_remediation: null,
  incomplete_reason: null,
  ...over,
});

export const remediationAction = (over: Partial<RemediationActionItem> = {}): RemediationActionItem => ({
  id: "rem-1",
  incident_id: "inc-1",
  action_code: "purge_expired_queue",
  action_name: "清除過期佇列訊息",
  target: "agents",
  status: "succeeded",
  triggered_by: "user",
  triggered_by_user_id: ME_ID,
  task_id: null,
  reason: null,
  precheck: null,
  result: null,
  verification: null,
  error: null,
  started_at: "2026-12-25T01:45:00Z",
  finished_at: "2026-12-25T01:45:05Z",
  audit_log_id: null,
  ...over,
});

export const opsSettings = (over: Partial<OpsSettings> = {}): OpsSettings => ({
  auto_remediation_enabled: true,
  hourly_limit_default: 3,
  actions: [
    {
      code: "rerun_task",
      name: "重跑任務",
      description: "重跑卡住或逾時的 Agent 任務，最多一次",
      target_type: "agent_task",
      enabled: true,
      hourly_limit: null,
      effective_hourly_limit: 3,
    },
    {
      code: "purge_expired_queue",
      name: "清除過期佇列訊息",
      description: "清除過期的佇列訊息",
      target_type: "queue",
      enabled: true,
      hourly_limit: 5,
      effective_hourly_limit: 5,
    },
    {
      code: "release_temp_attachments",
      name: "釋放附件暫存檔",
      description: "釋放過期的附件暫存檔",
      target_type: "attachment_temp",
      enabled: false,
      hourly_limit: null,
      effective_hourly_limit: 3,
    },
  ],
  observation: { minutes: 10, failure_threshold: 3 },
  notification_routing: {
    severities: {
      critical: ["in_app", "teams", "email"],
      high: ["in_app", "teams", "email"],
      medium: ["in_app"],
      low: ["in_app"],
    },
    teams_connection_id: null,
    email_connection_id: null,
  },
  maintenance_agent: { code: "A12", status: "enabled", implemented: true },
  updated_at: "2026-12-24T00:00:00Z",
  updated_by: null,
  ...over,
});

export const report = (over: Partial<OpsReportItem> = {}): OpsReportItem => ({
  id: "rep-1",
  period_type: "weekly",
  period_start: "2026-11-01T16:00:00Z",
  period_end: "2026-11-08T16:00:00Z",
  title: "維運週報 2026-11-02 ～ 2026-11-08",
  generated_at: "2026-11-09T00:00:00Z",
  generated_by: "schedule",
  generated_by_user_id: null,
  headline: { availability_percent: 99.95, incident_total: 5, cost_twd: 1234.5, ai_summary: "generated" },
  ...over,
});

export const reportDetail = (over: Partial<OpsReportDetail> = {}): OpsReportDetail => ({
  ...report(over),
  content: "# 維運週報\n\n## 關鍵指標\n\n| 指標 | 數值 |\n| --- | --- |\n| 異常數 | 5 |\n\n- 重點**加粗**\n",
  metrics: {},
  ...over,
});
