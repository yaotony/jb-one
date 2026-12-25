import type {
  AlertRule,
  AlertSilence,
  IncidentDetail,
  IncidentEvent,
  IncidentItem,
  IncidentStreamEvent,
  OpsOverview,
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
