/**
 * AI 任務、SSE 事件、規格文件的型別（P2-c，#27）。
 * 後端對應：apps/api/app/schemas/tasks.py（`POST /api/v1/ai/generate`、`/api/v1/ai/tasks/{id}`、
 * `/api/v1/ai/tasks/{id}/logs`、`POST /api/v1/ai/events/ticket`、`/api/v1/projects/{id}/events`、
 * `/api/v1/ai/tasks/{id}/events`、`/api/v1/projects/{id}/specifications`、`/api/v1/specifications/{id}`）
 * 與 apps/api/app/services/task_events.py（SSE 事件 payload）。
 */

import type { Message } from "./conversations";

/** 任務狀態機；這張票只會出現 queued／running／succeeded／failed／not_implemented。 */
export type TaskStatus =
  | "queued"
  | "running"
  | "waiting_user"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "handed_over"
  | "not_implemented";

export type DocumentType = "prd" | "srs" | "user_stories" | "acceptance_criteria" | "business_rules" | "structured";

export interface TaskError {
  code: string;
  /** 給使用者看的原因 */
  message: string;
  stage: string | null;
}

export interface TaskUsage {
  input_tokens: number;
  output_tokens: number;
  /** NT$，小數 4 位（只用於顯示） */
  cost_twd: number;
}

export interface AgentTask {
  id: string;
  project_id: string;
  conversation_id: string | null;
  parent_task_id: string | null;
  agent_code: string;
  task_type: string;
  /** 子任務的階段代碼（requirement、architecture…）；父任務為 null */
  stage: string | null;
  name: string;
  order_index: number;
  implemented: boolean;
  status: TaskStatus;
  error: TaskError | null;
  result: Record<string, unknown> | null;
  budget_tokens: number;
  timeout_seconds: number;
  max_retries: number;
  retry_count: number;
  cancel_requested: boolean;
  created_by: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  /** 父任務是自己加全部子任務的合計 */
  usage: TaskUsage;
  children: AgentTask[];
  /** 父任務最新事件 id；訂閱 SSE 時帶上可接續 */
  last_event_id: number | null;
}

export interface GenerateRequest {
  project_id: string;
  conversation_id?: string | null;
  request: string;
  attachment_ids?: string[];
}

export interface GenerateResult {
  task_id: string;
  conversation_id: string;
  /** 這次需求的使用者訊息（已寫入對話） */
  message: Message;
  estimated_steps: number;
  task: AgentTask;
}

export interface TaskExecution {
  id: string;
  task_id: string;
  stage: string | null;
  agent_code: string;
  attempt: number;
  model_name: string | null;
  token_input: number;
  token_output: number;
  cost_twd: number;
  engine_version: string;
  status: string;
  /** 每筆 {at, type: status|step|llm_call|llm_error|tool|warning, ...} */
  log: Record<string, unknown>[];
  started_at: string;
  completed_at: string | null;
}

export interface EventTicket {
  ticket: string;
  expires_in: number;
}

export interface SpecificationItem {
  id: string;
  project_id: string;
  conversation_id: string | null;
  source_task_id: string | null;
  document_type: DocumentType;
  /** PRD.md、SRS.md…、REQUIREMENTS.json */
  filename: string;
  version: number;
  status: "draft" | "confirmed";
  created_at: string;
}

export interface Specification extends SpecificationItem {
  content: string | null;
  structured: Record<string, unknown> | null;
}

// ---- SSE 事件（`event:` 欄位＝event_type；`id:`＝task_events.id） ----

export type TaskEventType =
  | "task.status"
  | "stage.started"
  | "stage.completed"
  | "stage.failed"
  | "message.created"
  | "document.created"
  | "usage.updated"
  | "heartbeat";

export interface TaskStatusPayload {
  task_id: string;
  parent_task_id: string | null;
  conversation_id: string | null;
  stage: string | null;
  status: TaskStatus;
  error: TaskError | null;
}

export interface StagePayload extends TaskStatusPayload {
  agent_code: string;
  name: string;
  order_index: number;
  /** stage.started 才有：這個階段的流程節點（進度清單） */
  steps?: { key: string; label: string }[];
  result?: Record<string, unknown> | null;
}

export interface UsagePayload {
  task_id: string;
  parent_task_id: string;
  stage: string;
  step: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  cost_twd: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cost_twd: number;
  budget_tokens: number;
  used_tokens: number;
}

export interface MessageCreatedPayload {
  message: Message;
}

export interface DocumentCreatedPayload {
  task_id: string;
  parent_task_id: string;
  specification: SpecificationItem;
}

interface EventBase<T extends TaskEventType, P> {
  id: number;
  task_id: string;
  project_id: string;
  event_type: T;
  payload: P;
  created_at: string;
}

export type TaskEvent =
  | EventBase<"task.status", TaskStatusPayload>
  | EventBase<"stage.started", StagePayload>
  | EventBase<"stage.completed", StagePayload>
  | EventBase<"stage.failed", StagePayload>
  | EventBase<"usage.updated", UsagePayload>
  | EventBase<"message.created", MessageCreatedPayload>
  | EventBase<"document.created", DocumentCreatedPayload>;
