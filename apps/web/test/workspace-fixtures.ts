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

const STAGES: [string, string, string][] = [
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

/** 父任務＋10 個階段：需求分析依 `requirement` 狀態，其餘 not_implemented。 */
export function makeTask(
  overrides: Partial<AgentTask> = {},
  requirement: Partial<AgentTask> = {},
): AgentTask {
  const id = overrides.id ?? "t-1";
  const children = STAGES.map(([stage, code, name], index) =>
    baseTask({
      id: `${id}-${stage}`,
      parent_task_id: id,
      agent_code: code,
      task_type: stage,
      stage,
      name,
      order_index: index,
      implemented: index === 0,
      status: index === 0 ? "queued" : "not_implemented",
      last_event_id: null,
      ...(index === 0 ? requirement : {}),
    }),
  );
  return baseTask({ id, children, ...overrides });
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
