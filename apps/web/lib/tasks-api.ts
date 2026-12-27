import type {
  AgentTask,
  EventTicket,
  GenerateRequest,
  GenerateResult,
  ProjectContext,
  Specification,
  SpecificationFilter,
  SpecificationItem,
  TaskEvent,
  TaskEventType,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions } from "./api-client";
import { API_URL } from "./config";

const enc = encodeURIComponent;

function jsonFetch<T>(path: string, init: RequestInit = {}, options: ApiClientOptions = {}) {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

/** 一句話需求 → 任務（後端寫入使用者訊息、建任務樹、交給 worker）。 */
export function generate(body: GenerateRequest, options?: ApiClientOptions) {
  return jsonFetch<GenerateResult>("/api/v1/ai/generate", { method: "POST", body: JSON.stringify(body) }, options);
}

export function getTask(taskId: string, options?: ApiClientOptions) {
  return jsonFetch<AgentTask>(`/api/v1/ai/tasks/${enc(taskId)}`, {}, options);
}

/** 取消任務（發起人或 `ai.tasks.manage`）；執行中的任務回應時 `cancel_requested=true`，停下後由 SSE 通知。 */
export function cancelTask(taskId: string, options?: ApiClientOptions) {
  return jsonFetch<AgentTask>(`/api/v1/ai/tasks/${enc(taskId)}/cancel`, { method: "POST" }, options);
}

/** 重新執行失敗的任務（同一任務 retry_count+1；達上限回 409 `AI_RETRY_LIMIT_REACHED`）。 */
export function retryTask(taskId: string, options?: ApiClientOptions) {
  return jsonFetch<AgentTask>(`/api/v1/ai/tasks/${enc(taskId)}/retry`, { method: "POST" }, options);
}

/**
 * 確認需求文件後開始生成應用（#86）：任務停在 `waiting_user`／`confirm_documents` 時才可呼叫，
 * 專案 Owner 或任務發起人；六份文件要全部已確認。
 */
export function continueTask(taskId: string, options?: ApiClientOptions) {
  return jsonFetch<AgentTask>(`/api/v1/ai/tasks/${enc(taskId)}/continue`, { method: "POST" }, options);
}

/** 資訊中心人工接管（`ai.tasks.manage`）。 */
export function handoverTask(taskId: string, options?: ApiClientOptions) {
  return jsonFetch<AgentTask>(`/api/v1/ai/tasks/${enc(taskId)}/handover`, { method: "POST" }, options);
}

export function createEventTicket(projectId: string, options?: ApiClientOptions) {
  return jsonFetch<EventTicket>(
    "/api/v1/ai/events/ticket",
    { method: "POST", body: JSON.stringify({ project_id: projectId }) },
    options,
  );
}

/**
 * 專案的規格文件（不含內容）。預設每段對話每種文件只回最新版本；
 * `filter` 可依類型、狀態、版本篩選，`latest: false` 列出全部版本（版本切換用）。
 */
export function listSpecifications(
  projectId: string,
  conversationId: string | null,
  options?: ApiClientOptions,
  filter: Omit<SpecificationFilter, "conversation_id"> = {},
) {
  const query = new URLSearchParams();
  if (conversationId) query.set("conversation_id", conversationId);
  if (filter.type) query.set("type", filter.type);
  if (filter.status) query.set("status", filter.status);
  if (filter.version !== undefined) query.set("version", String(filter.version));
  if (filter.latest !== undefined) query.set("latest", String(filter.latest));
  return jsonFetch<SpecificationItem[]>(`/api/v1/projects/${enc(projectId)}/specifications?${query}`, {}, options);
}

/** 把這一版標成已確認（Owner 或管理者）；同專案同類型原本已確認的那份改成 superseded。 */
export function confirmSpecification(id: string, options?: ApiClientOptions) {
  return jsonFetch<Specification>(`/api/v1/specifications/${enc(id)}/confirm`, { method: "POST" }, options);
}

/** AI 記得的專案摘要與組裝上下文時帶入的文件。 */
export function getProjectContext(projectId: string, options?: ApiClientOptions) {
  return jsonFetch<ProjectContext>(`/api/v1/projects/${enc(projectId)}/context`, {}, options);
}

/** 要求 AI 重新整理專案摘要（成員可用；會呼叫模型）。 */
export function refreshProjectContext(projectId: string, options?: ApiClientOptions) {
  return jsonFetch<ProjectContext>(`/api/v1/projects/${enc(projectId)}/context/refresh`, { method: "POST" }, options);
}

export function getSpecification(id: string, options?: ApiClientOptions) {
  return jsonFetch<Specification>(`/api/v1/specifications/${enc(id)}`, {}, options);
}

// ---- SSE ----

/** EventSource 需要的最小介面（測試注入假的實作）。 */
export interface EventSourceLike {
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void;
  close(): void;
  onerror: ((event: Event) => void) | null;
  onopen: ((event: Event) => void) | null;
}

export type EventSourceFactory = (url: string) => EventSourceLike;

export const TASK_EVENT_TYPES: Exclude<TaskEventType, "heartbeat">[] = [
  "task.status",
  "stage.started",
  "stage.completed",
  "stage.failed",
  "message.created",
  "document.created",
  "usage.updated",
  "artifact.created",
  "pr.opened",
  "build.started",
  "build.check",
  "build.completed",
  "build.failed",
  // P4-f #54：合併與測試環境部署（畫面由 #55 第二部分處理；先訂閱，事件會進到 onEvent）
  "pr.merged",
  "deploy.completed",
  "deploy.rolled_back",
  // P5-b1 #75：QA 自動測試的開始、每批案例完成、結束（測試階段卡）
  "qa.started",
  "qa.case.completed",
  "qa.completed",
];

export interface ProjectEventsOptions extends ApiClientOptions {
  /** 預設用瀏覽器的 EventSource；沒有（例如測試環境）時不連線。 */
  eventSource?: EventSourceFactory;
  /** 重連等待的最短與最長毫秒數（指數退避） */
  retryDelayMs?: number;
  maxRetryDelayMs?: number;
}

export function projectEventsUrl(projectId: string, ticket: string, lastEventId: number | null, baseUrl?: string) {
  const query = new URLSearchParams({ ticket });
  if (lastEventId !== null) query.set("last_event_id", String(lastEventId));
  const base = (baseUrl ?? API_URL).replace(/\/+$/, "");
  return `${base}/api/v1/projects/${enc(projectId)}/events?${query}`;
}

function defaultFactory(): EventSourceFactory | null {
  if (typeof window === "undefined" || typeof window.EventSource === "undefined") return null;
  return (url) => new window.EventSource(url) as unknown as EventSourceLike;
}

/**
 * 訂閱整個 Project 的任務事件。EventSource 不能帶 Authorization header，所以每次連線前先用
 * `POST /ai/events/ticket` 換一次性 ticket 放在 query。ticket 只能用一次，瀏覽器內建的自動重連
 * 會被拒絕，所以出錯時自己關掉、換新 ticket，帶 `last_event_id` 重連（伺服器從資料庫補發）。
 * 回傳取消訂閱的函式。
 */
export function subscribeProjectEvents(
  projectId: string,
  onEvent: (event: TaskEvent) => void,
  options: ProjectEventsOptions = {},
): () => void {
  const factory = options.eventSource ?? defaultFactory();
  if (!factory) return () => {};
  const minDelay = options.retryDelayMs ?? 1000;
  const maxDelay = options.maxRetryDelayMs ?? 30000;
  let lastEventId: number | null = null;
  let source: EventSourceLike | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let delay = minDelay;
  let closed = false;

  const schedule = () => {
    if (closed) return;
    timer = setTimeout(() => void connect(), delay);
    delay = Math.min(delay * 2, maxDelay);
  };

  const connect = async () => {
    timer = null;
    if (closed) return;
    const ticket = await createEventTicket(projectId, options);
    if (closed) return;
    if (!ticket.ok) {
      schedule();
      return;
    }
    const current = factory(projectEventsUrl(projectId, ticket.data.ticket, lastEventId, options.baseUrl));
    source = current;
    current.onopen = () => {
      delay = minDelay;
    };
    current.onerror = () => {
      current.close();
      if (source === current) source = null;
      schedule();
    };
    for (const type of TASK_EVENT_TYPES) {
      current.addEventListener(type, (message) => {
        let event: TaskEvent;
        try {
          event = JSON.parse(message.data) as TaskEvent;
        } catch {
          return;
        }
        if (typeof event.id === "number") {
          if (lastEventId !== null && event.id <= lastEventId) return;
          lastEventId = event.id;
        }
        delay = minDelay;
        onEvent(event);
      });
    }
  };

  void connect();
  return () => {
    closed = true;
    if (timer) clearTimeout(timer);
    source?.close();
    source = null;
  };
}
