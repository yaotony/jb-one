import type { BuildCheckStatus, BuildStatus, BuildTrigger } from "@jb-one/shared-types";

import { Pill, type PillTone } from "@/components/ui/pill";

const BUILD_STATUS: Record<BuildStatus, { tone: PillTone; label: string }> = {
  queued: { tone: "gray", label: "排隊中" },
  building: { tone: "info", label: "建置中" },
  checking: { tone: "info", label: "檢查中" },
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "失敗" },
};

const CHECK_STATUS: Record<BuildCheckStatus, { tone: PillTone; label: string }> = {
  passed: { tone: "ok", label: "通過" },
  failed: { tone: "bad", label: "未通過" },
  skipped: { tone: "gray", label: "略過" },
  // 平台問題（例如弱點資料庫過期）：不是程式碼的錯，用警示色與「無法執行」和「未通過」區分
  error: { tone: "warn", label: "無法執行" },
};

export const TRIGGER_LABEL: Record<BuildTrigger, string> = {
  manual: "手動",
  agent: "AI 任務",
  merge: "合併",
};

/** 建置還在進行中（要輪詢）。 */
export function isBuildInProgress(status: BuildStatus): boolean {
  return status === "queued" || status === "building" || status === "checking";
}

export function BuildStatusPill({ status }: { status: BuildStatus }) {
  const { tone, label } = BUILD_STATUS[status];
  return <Pill tone={tone}>{label}</Pill>;
}

export function CheckStatusPill({ status }: { status: BuildCheckStatus }) {
  const { tone, label } = CHECK_STATUS[status];
  return <Pill tone={tone}>{label}</Pill>;
}

export function shortCommit(commit: string): string {
  return commit.slice(0, 7);
}

/** 毫秒轉成給人看的耗時；沒有值就顯示破折號。 */
export function formatDuration(ms: number | null): string {
  if (ms === null) return "—";
  if (ms < 1000) return `${ms} 毫秒`;
  const seconds = Math.round(ms / 100) / 10;
  if (seconds < 60) return `${seconds} 秒`;
  const total = Math.round(ms / 1000);
  return `${Math.floor(total / 60)} 分 ${total % 60} 秒`;
}

/** ISO 時間取到分鐘（資料字體）；格式不對就原樣顯示。 */
export function formatDateTime(iso: string): string {
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(iso) ? iso.slice(0, 16).replace("T", " ") : iso;
}
