import type { AgentTask, TaskStatus } from "@jb-one/shared-types";

import type { OrderStage, OrderStep } from "@/components/ui/order";

export type StepState = "done" | "doing" | "pending" | "failed";

export interface StepDefinition {
  key: string;
  label: string;
}

/** Requirement Agent 的流程節點（與 apps/agent-engine 的 STEP_LABELS 一致；stage.started 也會帶）。 */
export const REQUIREMENT_STEPS: StepDefinition[] = [
  { key: "context", label: "讀取對話與附件" },
  { key: "vision", label: "辨識圖片附件" },
  { key: "generate", label: "產生需求文件" },
  { key: "documents", label: "儲存文件與回覆摘要" },
];

export const NOT_IMPLEMENTED_NOTE = "Phase 3 起提供";

export const TASK_STATUS_LABEL: Record<TaskStatus, { label: string; tone: "ok" | "warn" | "bad" | "info" | "gray" }> = {
  queued: { label: "排隊中", tone: "gray" },
  running: { label: "執行中", tone: "info" },
  waiting_user: { label: "等待回覆", tone: "warn" },
  succeeded: { label: "已完成", tone: "ok" },
  failed: { label: "失敗", tone: "bad" },
  cancelled: { label: "已取消", tone: "gray" },
  handed_over: { label: "人工處理", tone: "warn" },
  not_implemented: { label: "尚未提供", tone: "gray" },
};

const ORDER_STAGE: Record<TaskStatus, OrderStage> = {
  queued: "pending",
  running: "doing",
  waiting_user: "doing",
  succeeded: "done",
  failed: "failed",
  cancelled: "failed",
  handed_over: "failed",
  not_implemented: "skipped",
};

/** 子任務（階段）→ 工單格子：done 黃、doing 粉、not_implemented 灰字「Phase 3 起提供」。 */
export function orderSteps(task: AgentTask): OrderStep[] {
  return [...task.children]
    .sort((a, b) => a.order_index - b.order_index)
    .map((child) => ({
      id: child.id,
      who: child.agent_code,
      what: child.name,
      stage: ORDER_STAGE[child.status],
      note: child.status === "not_implemented" ? NOT_IMPLEMENTED_NOTE : undefined,
    }));
}

/**
 * 目前階段的細項狀態（`.progress-list`）。事件只有 usage.updated 帶 step，所以用
 * 「最後一次用量的步驟」與「已產出的文件數」推算進度。
 */
export function stepStates(
  steps: StepDefinition[],
  status: TaskStatus | undefined,
  lastStep: string | null,
  documentCount: number,
): StepState[] {
  if (status === "succeeded") return steps.map(() => "done");
  if (!status || status === "queued" || status === "not_implemented") return steps.map(() => "pending");
  const index = (key: string) => Math.max(0, steps.findIndex((s) => s.key === key));
  let current: number;
  if (documentCount > 0 || lastStep === "generate") current = index("documents");
  else current = index("generate");
  const active: StepState = status === "running" || status === "waiting_user" ? "doing" : "failed";
  return steps.map((_, i) => (i < current ? "done" : i === current ? active : "pending"));
}

const NUMBER = new Intl.NumberFormat("zh-TW");

export function formatTokens(value: number): string {
  return NUMBER.format(value);
}

export function formatCost(value: number): string {
  return `NT$${value < 1 ? value.toFixed(4) : value.toFixed(2)}`;
}
