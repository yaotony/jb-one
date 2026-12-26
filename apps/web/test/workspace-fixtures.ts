import type { AgentTask, Attachment, Conversation, Message, SpecificationItem } from "@jb-one/shared-types";

export function makeConversation(overrides: Partial<Conversation> = {}): Conversation {
  return {
    id: "c-1",
    project_id: "p-1",
    title: "請假流程需求",
    status: "open",
    created_by: { id: "u-1", employee_no: "E001", username: "alice" },
    last_message_at: "2026-12-24T02:00:00Z",
    message_count: 1,
    created_at: "2026-12-23T02:00:00Z",
    updated_at: "2026-12-24T02:00:00Z",
    ...overrides,
  };
}

export function makeAttachment(overrides: Partial<Attachment> = {}): Attachment {
  return {
    id: "a-1",
    project_id: "p-1",
    conversation_id: "c-1",
    message_id: null,
    filename: "需求說明.pdf",
    mime: "application/pdf",
    size_bytes: 2048,
    has_text: true,
    excerpt: "特休需提前三天申請，主管核准後生效。",
    has_thumbnail: false,
    created_by: "u-1",
    created_at: "2026-12-24T02:00:00Z",
    ...overrides,
  };
}

export function makeMessage(overrides: Partial<Message> = {}): Message {
  return {
    id: "m-1",
    conversation_id: "c-1",
    role: "user",
    agent_code: null,
    author: { id: "u-1", employee_no: "E001", username: "alice" },
    is_mine: true,
    content: "幫我做一套請假系統",
    attachments: [],
    task_id: null,
    created_at: "2026-12-24T02:00:00Z",
    ...overrides,
  };
}

/** P4-d 之後的階段表（stage → 名稱 → agent_code）。 */
const STAGES: [string, string, string][] = [
  ["requirement", "A02", "需求分析"],
  ["architecture", "A03", "架構設計"],
  ["database", "A05", "資料庫設計"],
  ["backend", "A06", "後端"],
  ["frontend", "A07", "前端"],
  ["build", "A11", "建置與檢查"],
  ["deployment", "A11", "測試環境部署"],
];

/** Metadata 生成（#86）之後的階段表：需求→應用架構→資料模型→UI→流程→產生版本→合約→程式碼階段。 */
const GENERATION_STAGES: [string, string, string][] = [
  ["requirement", "A02", "需求分析"],
  ["app_skeleton", "A03", "應用架構"],
  ["data_model", "A05", "資料模型"],
  ["ui", "A04", "UI 生成"],
  ["workflow", "A08", "流程"],
  ["app_release", "A11", "產生版本與測試部署"],
  ["architecture", "A03", "架構設計"],
  ["database", "A05", "資料庫設計"],
  ["backend", "A06", "後端"],
  ["frontend", "A07", "前端"],
  ["build", "A11", "建置與檢查"],
  ["deployment", "A11", "測試環境部署"],
];

/** P4-d 之前的舊任務樹：ui／workflow／testing／security 仍保留（not_implemented）。 */
const LEGACY_STAGES: [string, string, string][] = [
  ["requirement", "A02", "需求分析"],
  ["architecture", "A03", "架構設計"],
  ["database", "A05", "資料庫設計"],
  ["ui", "A04", "UI 生成"],
  ["backend", "A06", "後端"],
  ["frontend", "A07", "前端"],
  ["workflow", "A08", "流程"],
  ["testing", "A09", "測試"],
  ["security", "A10", "安全檢查"],
  ["deployment", "A11", "部署"],
];

function baseTask(overrides: Partial<AgentTask>): AgentTask {
  return {
    id: "t-1",
    project_id: "p-1",
    conversation_id: "c-1",
    parent_task_id: null,
    agent_code: "A01",
    task_type: "generate",
    stage: null,
    name: "AI 生成",
    order_index: 0,
    implemented: true,
    status: "queued",
    error: null,
    result: null,
    budget_tokens: 300000,
    timeout_seconds: 900,
    max_retries: 2,
    retry_count: 0,
    cancel_requested: false,
    created_by: "u-1",
    created_at: "2026-12-25T03:00:00Z",
    started_at: null,
    completed_at: null,
    usage: { input_tokens: 0, output_tokens: 0, cost_twd: 0 },
    children: [],
    last_event_id: 2,
    ...overrides,
  };
}

function buildTask(
  stages: [string, string, string][],
  overrides: Partial<AgentTask>,
  patch: (stage: string, index: number) => Partial<AgentTask>,
): AgentTask {
  const id = overrides.id ?? "t-1";
  const children = stages.map(([stage, code, name], index) =>
    baseTask({
      id: `${id}-${stage}`,
      parent_task_id: id,
      agent_code: code,
      task_type: stage,
      stage,
      name,
      order_index: index,
      last_event_id: null,
      ...patch(stage, index),
    }),
  );
  return baseTask({ id, children, ...overrides });
}

/**
 * 父任務＋7 個階段：需求分析依 `requirement` 狀態，其餘階段 queued（程式碼階段 implemented 也是 true）。
 * `stages` 可依階段代碼覆寫子任務（例如 architecture 的 waiting_user、database 的 skipped）。
 */
export function makeTask(
  overrides: Partial<AgentTask> = {},
  requirement: Partial<AgentTask> = {},
  stages: Record<string, Partial<AgentTask>> = {},
): AgentTask {
  return buildTask(STAGES, overrides, (stage, index) => ({
    implemented: true,
    status: "queued",
    ...(index === 0 ? requirement : {}),
    ...(stages[stage] ?? {}),
  }));
}

/** Metadata 生成任務樹（12 個階段）；`stages` 依階段代碼覆寫子任務，預設都是 queued。 */
export function makeGenerationTask(
  overrides: Partial<AgentTask> = {},
  stages: Record<string, Partial<AgentTask>> = {},
): AgentTask {
  return buildTask(GENERATION_STAGES, overrides, (stage) => ({
    implemented: true,
    status: "queued",
    ...(stages[stage] ?? {}),
  }));
}

/** 舊任務樹（10 個階段，只有需求分析可執行）。 */
export function makeLegacyTask(overrides: Partial<AgentTask> = {}, requirement: Partial<AgentTask> = {}): AgentTask {
  return buildTask(LEGACY_STAGES, overrides, (_stage, index) => ({
    implemented: index === 0,
    status: index === 0 ? "queued" : "not_implemented",
    ...(index === 0 ? requirement : {}),
  }));
}

export function makeSpec(overrides: Partial<SpecificationItem> = {}): SpecificationItem {
  return {
    id: "s-prd",
    project_id: "p-1",
    conversation_id: "c-1",
    source_task_id: "t-1-requirement",
    document_type: "prd",
    filename: "PRD.md",
    version: 1,
    status: "draft",
    created_at: "2026-12-25T03:01:00Z",
    ...overrides,
  };
}
