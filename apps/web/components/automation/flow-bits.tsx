"use client";

import type { FlowLastRun, FlowStatus, RunStatus } from "@jb-one/shared-types";
import * as React from "react";

import { formatTimestamp } from "@/components/admin/audit-admin";
import { useAuth } from "@/components/auth/auth-provider";
import { Pill, type PillTone } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";

export const FLOW_STATUS_LABEL: Record<FlowStatus, { label: string; tone: PillTone }> = {
  draft: { label: "草稿", tone: "gray" },
  active: { label: "啟用中", tone: "ok" },
  disabled: { label: "已停用", tone: "warn" },
};

export const RUN_STATUS_LABEL: Record<RunStatus, { label: string; tone: PillTone }> = {
  queued: { label: "排隊中", tone: "gray" },
  running: { label: "執行中", tone: "info" },
  succeeded: { label: "成功", tone: "ok" },
  failed: { label: "失敗", tone: "bad" },
};

/** 觸發事件的中文名稱（與後端 `GET /automation/catalog` 相同；沒對到時顯示代碼）。 */
export const TRIGGER_LABEL: Record<string, string> = {
  "specification.confirmed": "規格文件確認",
  "agent_task.completed": "AI 任務完成",
  "agent_task.failed": "AI 任務失敗",
  "schedule.tick": "排程",
  // 應用的資料與簽核事件（Metadata Runtime 寫進 outbox，#68）
  "record.created": "資料新增",
  "record.updated": "資料修改",
  "record.deleted": "資料刪除",
  "record.transitioned": "資料狀態變更",
  "record.closed": "資料結案",
  "approval.submitted": "送出簽核",
  "approval.approved": "簽核核准",
  "approval.rejected": "簽核退回",
  "approval.returned": "退回補件",
  "approval.completed": "簽核完成",
  "approval.overdue": "簽核逾期提醒",
};

export const SCHEDULE_TICK = "schedule.tick";

export const triggerLabel = (code: string) => TRIGGER_LABEL[code] ?? code;

export function FlowStatusPill({ status }: { status: FlowStatus }) {
  const meta = FLOW_STATUS_LABEL[status];
  return <Pill tone={meta.tone}>{meta.label}</Pill>;
}

export function RunStatusPill({ status }: { status: RunStatus }) {
  const meta = RUN_STATUS_LABEL[status];
  return <Pill tone={meta.tone}>{meta.label}</Pill>;
}

export const formatTime = (value: string | null | undefined) => (value ? formatTimestamp(value) : "—");

export function LastRunCell({ run }: { run: FlowLastRun | null }) {
  if (!run) return <span className="text-ink-3">尚未執行</span>;
  return (
    <>
      <RunStatusPill status={run.status} />
      <span className="data block text-xs text-ink-3">{formatTime(run.started_at ?? run.created_at)}</span>
    </>
  );
}

/** 自動化中心的頁面都需要 `automation.read`；沒有時不呼叫 API。 */
export function RequireAutomationRead({ children }: { children: React.ReactNode }) {
  const { status, me } = useAuth();
  if (status === "loading") return <LoadingState />;
  if (!(me?.permissions ?? []).includes("automation.read")) {
    return <ErrorState title="沒有權限檢視自動化中心">需要「檢視自動化流程」權限，請洽 IT Admin。</ErrorState>;
  }
  return <>{children}</>;
}
