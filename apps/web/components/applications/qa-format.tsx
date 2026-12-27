import type {
  AppVersionQaStatus,
  QaCaseType,
  QaCounts,
  QaResultStatus,
  QaRun,
  QaRunStatus,
  QaSummary,
} from "@jb-one/shared-types";

import { Pill, type PillTone } from "@/components/ui/pill";

import { DASH } from "./application-status";

/** 案例類型的中文名稱（顯示順序也依這個）。 */
export const QA_TYPE_LABEL: Record<QaCaseType, string> = {
  api: "API",
  permission: "權限",
  workflow: "流程",
  unit: "單元",
  e2e: "E2E",
};

export const QA_TYPE_ORDER: readonly QaCaseType[] = ["api", "permission", "workflow", "unit", "e2e"];

const RUN_STATUS: Record<QaRunStatus, { tone: PillTone; label: string }> = {
  queued: { tone: "gray", label: "排隊中" },
  running: { tone: "info", label: "執行中" },
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "未通過" },
  cancelled: { tone: "gray", label: "已取消" },
  error: { tone: "warn", label: "環境異常" },
};

export function qaRunStatusLabel(status: QaRunStatus): string {
  return RUN_STATUS[status]?.label ?? status;
}

export function QaRunStatusPill({ status }: { status: QaRunStatus }) {
  const entry = RUN_STATUS[status];
  return <Pill tone={entry?.tone ?? "gray"}>{entry?.label ?? status}</Pill>;
}

/** 執行還沒結束（會變化、需要輪詢）。 */
export function isQaActive(status: QaRunStatus): boolean {
  return status === "queued" || status === "running";
}

const RESULT_STATUS: Record<QaResultStatus, { tone: PillTone; label: string }> = {
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "失敗" },
  error: { tone: "warn", label: "錯誤" },
  skipped: { tone: "gray", label: "略過" },
};

export function QaResultPill({ status }: { status: QaResultStatus }) {
  const entry = RESULT_STATUS[status];
  return <Pill tone={entry?.tone ?? "gray"}>{entry?.label ?? status}</Pill>;
}

const VERSION_QA_STATUS: Record<AppVersionQaStatus, { tone: PillTone; label: string }> = {
  not_run: { tone: "gray", label: "未執行" },
  running: { tone: "info", label: "執行中" },
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "未通過" },
};

/** 版本頁的 QA 狀態（樣式比照 `VersionScanPill`）。 */
export function VersionQaPill({ status }: { status: AppVersionQaStatus }) {
  const entry = VERSION_QA_STATUS[status];
  return <Pill tone={entry?.tone ?? "gray"}>{entry?.label ?? status}</Pill>;
}

export const QA_TRIGGER_LABEL: Record<QaRun["triggered_by"], string> = {
  agent: "AI 生成流程",
  user: "手動",
};

/** 各類型的「通過/總數」，依固定順序，只列 `by_type` 有的；沒有資料回空陣列。 */
export function typeBreakdown(summary: QaSummary): { type: QaCaseType; label: string; counts: QaCounts }[] {
  const byType = summary.by_type ?? {};
  return QA_TYPE_ORDER.flatMap((type) => {
    const counts = byType[type];
    return counts ? [{ type, label: QA_TYPE_LABEL[type], counts }] : [];
  });
}

/** 表格欄位用的各類型摘要（`API 5/6・權限 2/2`）；沒有任何案例顯示「—」。 */
export function QaTypeSummary({ summary }: { summary: QaSummary }) {
  const rows = typeBreakdown(summary);
  if (rows.length === 0) return <span className="text-ink-3">{DASH}</span>;
  return (
    <ul aria-label="各類型通過數" className="data space-y-0.5">
      {rows.map(({ type, label, counts }) => (
        <li key={type} data-failing={counts.failed + counts.error > 0 ? "true" : undefined}>
          {label} {counts.passed}/{counts.total}
        </li>
      ))}
    </ul>
  );
}

/** 通過率：`rate` 為 0～1；null 顯示「—」。 */
export function formatRate(rate: number | null): string {
  return rate === null ? DASH : `${Math.round(rate * 100)}%`;
}
