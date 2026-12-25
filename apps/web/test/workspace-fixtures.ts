import type { Attachment, Conversation, Message } from "@jb-one/shared-types";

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
