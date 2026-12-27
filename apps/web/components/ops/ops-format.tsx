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

/** 診斷分類（A12）→ 中文標籤。 */
export const DIAGNOSIS_CATEGORY_LABEL: Record<string, string> = {
  platform: "平台",
  application: "應用",
  data: "資料",
  external: "外部",
};

export const MAINTENANCE_DECISION_LABEL: Record<string, string> = {
  remediate: "白名單修復",
  manual: "建議人工處置",
  needs_data: "需要看實際資料",
};

export const EVIDENCE_SOURCE_LABEL: Record<string, string> = {
  logs: "日誌",
  metrics: "指標",
  tasks: "任務",
  deployments: "部署",
  incident: "異常紀錄",
};

export const REMEDIATION_STATUS_LABEL: Record<string, { label: string; tone: PillTone }> = {
  running: { label: "執行中", tone: "info" },
  succeeded: { label: "成功", tone: "ok" },
  verification_failed: { label: "驗證未通過", tone: "warn" },
  failed: { label: "失敗", tone: "bad" },
  refused: { label: "已拒絕", tone: "warn" },
  precheck_failed: { label: "前置檢查未通過", tone: "warn" },
};

/** 白名單動作的中文名稱（白名單固定在後端程式碼；沒列到的退回代碼）。 */
export const REMEDIATION_ACTION_NAME: Record<string, string> = {
  rerun_task: "重跑任務",
  purge_expired_queue: "清除過期佇列訊息",
  release_temp_attachments: "釋放附件暫存檔",
  restart_code_service: "重啟不健康的程式碼服務",
  restore_test_environment: "回復測試環境失敗部署",
};

export const REMEDIATION_TARGET_TYPE_LABEL: Record<string, string> = {
  agent_task: "Agent 任務",
  queue: "佇列",
  attachment_temp: "附件暫存檔",
  code_service: "程式碼服務",
  test_environment: "測試環境",
};

export const TRIGGERED_BY_LABEL: Record<string, string> = { agent: "Agent", user: "人工" };

const str = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const statusName = (value: unknown): string => {
  const key = str(value);
  return key ? (INCIDENT_STATUS_LABEL[key as IncidentStatus]?.label ?? key) : "—";
};

/** 修復動作類事件：「標題（動作代碼／目標）：原因或摘要」。 */
function actionLine(title: string, p: Record<string, unknown>): string {
  const code = str(p.action_code);
  const target = str(p.target);
  const where = [code, target].filter(Boolean).join(" → ");
  const detail = str(p.summary) ?? str(p.reason);
  return `${title}${where ? `（${where}）` : ""}${detail ? `：${detail}` : ""}`;
}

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
    case "diagnosis_requested":
      return withNote(p.trigger === "user" ? "人員要求重新診斷" : "已自動觸發診斷");
    case "diagnosis_completed": {
      const category = str(p.category);
      const decision = str(p.decision);
      const confidence = typeof p.confidence === "number" ? `，信心 ${Math.round(p.confidence * 100)}%` : "";
      const parts = [
        category ? `分類：${DIAGNOSIS_CATEGORY_LABEL[category] ?? category}` : null,
        decision ? `決定：${MAINTENANCE_DECISION_LABEL[decision] ?? decision}` : null,
      ].filter(Boolean);
      return `診斷完成${parts.length ? `（${parts.join("，")}${confidence}）` : ""}${str(p.summary) ? `：${str(p.summary)}` : ""}`;
    }
    case "diagnosis_incomplete":
      return `診斷未完成${str(p.reason) ? `：${str(p.reason)}` : ""}`;
    case "precheck_passed":
      return actionLine("動作前檢查通過", p);
    case "precheck_failed":
      return actionLine("動作前檢查未通過，沒有執行", p);
    case "action_started":
      return actionLine("開始執行修復", p);
    case "action_executed":
      return actionLine("修復已執行", p);
    case "action_failed":
      return actionLine("修復執行失敗", p);
    case "action_refused":
      return actionLine("修復被拒絕", p);
    case "verification_passed":
      return actionLine("動作後驗證通過", p);
    case "verification_failed":
      return actionLine("動作後驗證未通過", p);
    default:
      return str(p.summary) ?? str(p.message) ?? str(p.result) ?? str(p.action) ?? String(p.kind);
  }
}
