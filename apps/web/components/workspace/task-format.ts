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
  { key: "retrieve", label: "檢索知識庫" },
  { key: "generate", label: "產生需求文件" },
  { key: "documents", label: "儲存文件與回覆摘要" },
];

/** Architect Agent（A03）的流程節點（與 apps/agent-engine 一致；stage.started 也會帶）。 */
export const ARCHITECT_STEPS: StepDefinition[] = [
  { key: "context", label: "讀取需求文件與既有服務" },
  { key: "generate", label: "規劃服務合約" },
  { key: "contract", label: "儲存合約與回覆摘要" },
];

/** Metadata 階段（A03／A05／A04／A08）共用的流程節點（#86；與 apps/agent-engine generation 一致）。 */
export const GENERATION_STEPS: StepDefinition[] = [
  { key: "context", label: "讀取已確認文件與前面階段" },
  { key: "generate", label: "產生應用定義片段" },
  { key: "finish", label: "驗證通過、整理產出" },
];

/** 各 Metadata 階段「產生…」那一步的段落名稱。 */
const GENERATION_SECTION: Record<string, string> = {
  app_skeleton: "模組、選單與角色",
  data_model: "資料模型",
  ui: "頁面與儀表板",
  workflow: "簽核流程",
};

/** 產生版本與測試部署（app_release，平台邏輯、不呼叫模型）的流程節點（#86）。 */
export const RELEASE_STEPS: StepDefinition[] = [
  { key: "assemble", label: "組裝並驗證應用定義" },
  { key: "version", label: "建立應用版本" },
  { key: "dry_run", label: "檢查資料結構變更" },
  { key: "deploy", label: "部署到測試環境" },
];

/** Metadata 生成階段（#86）：應用架構、資料模型、UI、流程，最後是產生版本與測試部署。 */
export const METADATA_STAGES = ["app_skeleton", "data_model", "ui", "workflow", "app_release", "automation"];

/** 自動化流程階段（automation，A08）的流程節點（與 apps/agent-engine 一致；stage.started 也會帶）。 */
export const AUTOMATION_STEPS: StepDefinition[] = [
  { key: "context", label: "讀取需求與應用定義" },
  { key: "retrieve", label: "檢索知識庫" },
  { key: "generate", label: "產生自動化流程" },
  { key: "save", label: "寫入流程草稿" },
];

/** 依階段代碼選預設細項（stage.started 沒帶 steps 時用）。 */
export function defaultSteps(stage: string | null | undefined): StepDefinition[] {
  if (stage === "architecture") return ARCHITECT_STEPS;
  if (stage === "app_release") return RELEASE_STEPS;
  if (stage === "automation") return AUTOMATION_STEPS;
  if (stage && stage in GENERATION_SECTION) {
    return GENERATION_STEPS.map((step) =>
      step.key === "generate" ? { ...step, label: `產生${GENERATION_SECTION[stage]}` } : step,
    );
  }
  return REQUIREMENT_STEPS;
}

/** 確認文件閘門（#86）：需求文件做完、等人確認後才開始生成。 */
export const DOCUMENTS_AWAITING_LABEL = "需求文件待確認";
export const DOCUMENTS_PENDING_NOTE = "確認文件後開始";

/** 任務停在確認文件閘門：`waiting_user` 且 `result.waiting_reason === "confirm_documents"`。 */
export function isAwaitingDocuments(task: AgentTask): boolean {
  return task.status === "waiting_user" && task.result?.waiting_reason === "confirm_documents";
}

/** 程式碼階段：合約確認後排隊等待，這一版不會執行。 */
export const CODE_STAGES = ["database", "backend", "frontend", "build", "deployment"];

/** 工作區右欄「程式碼階段」清單的順序（P4-g）：架構設計→資料庫→後端→前端→建置與檢查→測試環境部署。 */
export const CODE_PIPELINE = ["architecture", "database", "backend", "frontend", "build", "deployment"];

export const AWAITING_MERGE_LABEL = "建置通過、待合併";
export const NEEDS_HUMAN_LABEL = "需要人處理";

export const CODE_PENDING_NOTE = "等待程式碼生成（後續版本提供）";
export const SKIPPED_NOTE = "不需要程式碼服務";
/** Metadata 應用（沒有程式碼服務）的後端／前端格子（#86）。 */
export const METADATA_SKIPPED_NOTE = "Metadata 應用不需要（沒有程式碼服務）";
export const CONTRACT_CONFIRMED_LABEL = "合約已確認，等待程式碼生成";

/**
 * 尚未提供的階段說明：依階段代碼。
 * testing 從 P5-b1 起會實際執行（子任務 `implemented=true`），只有舊任務樹的佔位才走到這裡。
 */
export function notImplementedNote(stage: string | null | undefined): string {
  if (stage === "ui" || stage === "workflow") return "Phase 3 起提供";
  if (stage === "testing" || stage === "security") return "Phase 5 起提供";
  return "尚未提供";
}

/** 父任務排隊中且服務合約已確認：等待程式碼生成（這一版不會執行）。 */
export function isContractConfirmed(task: AgentTask): boolean {
  return task.status === "queued" && task.result?.contract_status === "confirmed";
}

/** 程式碼階段做完、建置通過，停在待合併（父任務 `result.code_status`，P4-e #53）。 */
export function isAwaitingMerge(task: AgentTask): boolean {
  return task.status === "queued" && task.result?.code_status === "awaiting_merge";
}

export const WAITING_SECRETS_LABEL = "等待憑證";

/**
 * 部署階段在等應用憑證（P4-f #54）：子任務 `waiting_user` 且 `result.waiting_reason=secrets`，
 * 父任務彙總後同樣帶 `waiting_reason`／`missing_secrets`。不是這種等待就回 null。
 */
export function waitingSecrets(task: AgentTask): { missing: string[] } | null {
  const child = task.children.find((c) => c.status === "waiting_user" && c.result?.waiting_reason === "secrets");
  const parent = task.status === "waiting_user" && task.result?.waiting_reason === "secrets" ? task.result : null;
  const source = child?.result ?? parent;
  if (!source) return null;
  const names = source.missing_secrets ?? parent?.missing_secrets;
  return { missing: Array.isArray(names) ? names.map(String) : [] };
}

/** 子任務是不是在等應用憑證。 */
export function isWaitingSecrets(child: AgentTask): boolean {
  return child.status === "waiting_user" && child.result?.waiting_reason === "secrets";
}

/** 會讓人需要介入的程式碼階段失敗（自動修正用完、平台問題…）。 */
const HUMAN_STAGES = ["database", "backend", "frontend", "build"];

export function needsHuman(child: AgentTask): boolean {
  return child.status === "failed" && HUMAN_STAGES.includes(child.stage ?? "");
}

export const TASK_STATUS_LABEL: Record<TaskStatus, { label: string; tone: "ok" | "warn" | "bad" | "info" | "gray" }> = {
  queued: { label: "排隊中", tone: "gray" },
  running: { label: "執行中", tone: "info" },
  waiting_user: { label: "等待回覆", tone: "warn" },
  succeeded: { label: "已完成", tone: "ok" },
  failed: { label: "失敗", tone: "bad" },
  cancelled: { label: "已取消", tone: "gray" },
  handed_over: { label: "人工處理", tone: "warn" },
  not_implemented: { label: "尚未提供", tone: "gray" },
  skipped: { label: "不需要", tone: "gray" },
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
  skipped: "skipped",
};

function stageNote(task: AgentTask, child: AgentTask): string | undefined {
  if (child.status === "not_implemented") return notImplementedNote(child.stage);
  if (child.status === "skipped") {
    return child.stage === "backend" || child.stage === "frontend" ? METADATA_SKIPPED_NOTE : SKIPPED_NOTE;
  }
  if (child.status === "queued" && isAwaitingDocuments(task) && METADATA_STAGES.includes(child.stage ?? "")) {
    return DOCUMENTS_PENDING_NOTE;
  }
  if (child.status === "queued" && isAwaitingMerge(task) && child.stage === "deployment") return "待合併後部署";
  if (isWaitingSecrets(child)) return WAITING_SECRETS_LABEL;
  if (child.status === "queued" && isContractConfirmed(task) && CODE_STAGES.includes(child.stage ?? "")) {
    return CODE_PENDING_NOTE;
  }
  return undefined;
}

/** 子任務（階段）→ 工單格子：done 黃、doing 粉、not_implemented／skipped 灰字說明。 */
export function orderSteps(task: AgentTask): OrderStep[] {
  return [...task.children]
    .sort((a, b) => a.order_index - b.order_index)
    .map((child) => ({
      id: child.id,
      who: child.agent_code,
      what: child.name,
      stage: ORDER_STAGE[child.status],
      note: stageNote(task, child),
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
  if (!status || status === "queued" || status === "not_implemented" || status === "skipped") {
    return steps.map(() => "pending");
  }
  const index = (key: string) => Math.max(0, steps.findIndex((s) => s.key === key));
  let current: number;
  // 文件產出後（或最後一次用量是 generate）算到最後一步（documents／contract）
  if (documentCount > 0 || lastStep === "generate") current = Math.max(0, steps.length - 1);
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
