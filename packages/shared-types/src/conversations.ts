/**
 * 對話、訊息、附件的型別（P2-b，#26）。
 * 後端對應：apps/api/app/schemas/conversation.py（`/api/v1/projects/{id}/conversations`、
 * `/api/v1/conversations/{id}`、`/api/v1/conversations/{id}/messages`、
 * `/api/v1/projects/{id}/attachments`、`/api/v1/attachments/{id}`）。
 * 列表的 `meta` 是 `PageMeta`（admin.ts）；訊息由舊到新排序。
 */

import type { UserRef } from "./projects";

/** 對話狀態；waiting_user、completed 由 Agent 流程設定（之後的票），使用者只能封存／取消封存。 */
export type ConversationStatus = "open" | "waiting_user" | "completed" | "archived";

/** 訊息角色。 */
export type MessageRole = "user" | "agent" | "system";

export interface Conversation {
  id: string;
  project_id: string;
  title: string;
  status: ConversationStatus;
  created_by: UserRef;
  /** 最後一則訊息時間；還沒有訊息時為 null。 */
  last_message_at: string | null;
  message_count: number;
  created_at: string;
  updated_at: string;
}

export interface CreateConversationRequest {
  title: string;
}

/** 改名或封存（archived）／取消封存（open），至少給一個欄位。 */
export interface UpdateConversationRequest {
  title?: string;
  status?: "open" | "archived";
}

export interface Attachment {
  id: string;
  project_id: string;
  conversation_id: string | null;
  message_id: string | null;
  filename: string;
  mime: string;
  size_bytes: number;
  /** 是否抽出了文字（PDF／Word／Excel／純文字）。 */
  has_text: boolean;
  /** 抽出文字的前 300 字；沒有文字（例如圖片）時為 null。 */
  excerpt: string | null;
  /** 圖片才有縮圖：`GET /attachments/{id}/thumbnail`。 */
  has_thumbnail: boolean;
  created_by: string;
  created_at: string;
}

export interface Message {
  id: string;
  conversation_id: string;
  role: MessageRole;
  /** Agent 訊息的 Agent 代碼（例如 A02）；其他為 null。 */
  agent_code: string | null;
  /** 使用者訊息的發言人；Agent／系統訊息為 null。 */
  author: UserRef | null;
  /** 是否為目前使用者發的訊息。 */
  is_mine: boolean;
  content: string;
  attachments: Attachment[];
  task_id: string | null;
  created_at: string;
}

/** 內容與附件至少要有一個；附件必須是同一專案、還沒掛到其他訊息的。 */
export interface CreateMessageRequest {
  content: string;
  attachment_ids?: string[];
  /** 回覆哪個等待釐清的任務；不給時，對話有等待回覆的任務就視為回覆它（#28） */
  reply_to_task_id?: string | null;
}

/** 附件白名單（與後端 `attachment_files.py` 一致）。 */
export const ATTACHMENT_EXTENSIONS = [
  ".pdf",
  ".docx",
  ".xlsx",
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
  ".txt",
  ".md",
  ".markdown",
  ".csv",
] as const;

/** 單檔上限（與後端 `ATTACHMENT_MAX_BYTES` 預設一致）。 */
export const ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024;
