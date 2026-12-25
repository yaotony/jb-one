import type { IncidentEvent, IncidentEventType, IncidentSeverity, IncidentStatus } from "@jb-one/shared-types";

import { Pill, type PillTone } from "@/components/ui/pill";

/** 異常狀態（後端狀態機）→ 顯示名稱與膠囊色。 */
export const INCIDENT_STATUS_LABEL: Record<IncidentStatus, { label: string; tone: PillTone }> = {
  open: { label: "待處理", tone: "bad" },
  acknowledged: { label: "已確認", tone: "info" },
  diagnosing: { label: "診斷中", tone: "info" },
  auto_fixing: { label: "自動修復中", tone: "info" },
  waiting_human: { label: "待人工處置", tone: "warn" },
  resolved: { label: "已解決", tone: "ok" },
  false_positive: { label: "誤報", tone: "gray" },
};

export const INCIDENT_STATUSES = Object.keys(INCIDENT_STATUS_LABEL) as IncidentStatus[];

/** 嚴重度：形狀與文字都帶資訊，不只靠顏色（critical 與 high 都用紅系時由文字區分）。 */
export const SEVERITY_LABEL: Record<IncidentSeverity, { label: string; tone: PillTone }> = {
  critical: { label: "嚴重", tone: "bad" },
  high: { label: "高", tone: "warn" },
  medium: { label: "中", tone: "info" },
  low: { label: "低", tone: "gray" },
};

export const SEVERITIES = Object.keys(SEVERITY_LABEL) as IncidentSeverity[];

export function IncidentStatusPill({ status }: { status: IncidentStatus }) {
  const meta = INCIDENT_STATUS_LABEL[status] ?? { label: status, tone: "gray" as const };
  return <Pill tone={meta.tone}>{meta.label}</Pill>;
}

export function SeverityPill({ severity }: { severity: IncidentSeverity }) {
  const meta = SEVERITY_LABEL[severity] ?? { label: severity, tone: "gray" as const };
  return <Pill tone={meta.tone}>{meta.label}</Pill>;
}

export const EVENT_TYPE_LABEL: Record<IncidentEventType, { label: string; tone: PillTone }> = {
  alert: { label: "告警", tone: "bad" },
  diagnosis: { label: "診斷", tone: "info" },
  action: { label: "動作", tone: "warn" },
  verification: { label: "驗證", tone: "ok" },
  note: { label: "備註", tone: "gray" },
  status_change: { label: "狀態", tone: "info" },
};

const ACTOR_LABEL = { system: "系統", agent: "Maintenance Agent", user: "人員" } as const;
export const actorLabel = (actor: IncidentEvent["actor"]) => ACTOR_LABEL[actor] ?? actor;

const str = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const statusName = (value: unknown): string => {
  const key = str(value);
  return key ? (INCIDENT_STATUS_LABEL[key as IncidentStatus]?.label ?? key) : "—";
};

/** 時間軸一筆事件的一句話描述（依 `payload.kind`；沒有對應就退回 summary／message／kind）。 */
export function describeIncidentEvent(event: IncidentEvent): string {
  const p = event.payload;
  const note = str(p.note);
  const withNote = (text: string) => (note ? `${text}：${note}` : text);
  switch (p.kind) {
    case "created":
      return `告警觸發${str(p.rule_code) ? `（${str(p.rule_code)}）` : ""}`;
    case "merged":
      return `同一告警再次觸發${typeof p.occurrence_count === "number" ? `（第 ${p.occurrence_count} 次）` : ""}`;
    case "recovered":
      return "來源回報已恢復（異常仍待處理）";
    case "status_change":
      return withNote(`狀態 ${statusName(p.from)} → ${statusName(p.to)}`);
    case "assigned":
      return withNote(p.to ? "已指派負責人" : "已取消指派");
    case "note":
      return note ?? "（空白備註）";
    case "notified":
      return "已通知維運人員";
    case "silenced":
      return `靜音時段內，只記錄不通知${str(p.reason) ? `（${str(p.reason)}）` : ""}`;
    default:
      return str(p.summary) ?? str(p.message) ?? str(p.result) ?? str(p.action) ?? String(p.kind);
  }
}
