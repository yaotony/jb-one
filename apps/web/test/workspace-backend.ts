import type {
  AgentTask,
  Attachment,
  Conversation,
  Message,
  Project,
  ProjectContext,
  Specification,
  SpecificationItem,
} from "@jb-one/shared-types";
import { vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { errorBody, makeProject, ok } from "@/test/project-fixtures";
import { makeAttachment, makeConversation, makeMessage, makeTask } from "@/test/workspace-fixtures";

/** 工作區測試的假後端（對話、訊息、附件、AI 任務、SSE ticket、規格文件）。 */
export interface World {
  project: Project;
  conversations: Conversation[];
  messages: Record<string, Message[]>;
  calls: { method: string; path: string; body: unknown }[];
  /** 接下來幾次送訊息要失敗 */
  failSends: number;
  /** 已上傳的附件（送訊息時依 id 帶回） */
  attachments: Record<string, Attachment>;
  /** GET /ai/tasks/{id} 與 POST /ai/generate 回傳的任務 */
  tasks: Record<string, AgentTask>;
  /** 產出文件列表與內容 */
  specs: SpecificationItem[];
  specContents: Record<string, Specification>;
  /** 任務控制（cancel／retry／handover）要回的錯誤；沒有就照狀態機更新任務（#29） */
  taskActionError?: { status: number; code: string; message: string };
  /** 開始生成（POST /ai/tasks/{id}/continue）要回的錯誤；沒有就把任務轉成 queued（#86） */
  continueError?: { status: number; code: string; message: string };
  /** AI 專案摘要（GET /projects/p-1/context）與重新整理後的摘要（#28） */
  context?: ProjectContext;
  refreshedSummary?: string;
}

export const newWorld = (overrides: Partial<World> = {}): World => ({
  project: makeProject(),
  conversations: [
    makeConversation(),
    makeConversation({
      id: "c-2",
      title: "報表需求",
      status: "waiting_user",
      last_message_at: "2026-12-23T05:00:00Z",
      message_count: 0,
    }),
    makeConversation({ id: "c-3", title: "舊的討論", status: "archived", last_message_at: "2026-12-01T05:00:00Z" }),
  ],
  messages: {
    "c-1": [
      makeMessage(),
      makeMessage({
        id: "m-2",
        is_mine: false,
        author: { id: "u-2", employee_no: "E002", username: "bob" },
        content: "我補充一下：要能看剩餘天數",
        attachments: [makeAttachment({ message_id: "m-2" })],
        created_at: "2026-12-24T02:05:00Z",
      }),
      makeMessage({
        id: "m-3",
        role: "agent",
        agent_code: "A02",
        author: null,
        is_mine: false,
        content: "收到，我先整理需求。",
        created_at: "2026-12-24T02:06:00Z",
      }),
    ],
  },
  calls: [],
  failSends: 0,
  attachments: {},
  tasks: {},
  specs: [],
  specContents: {},
  ...overrides,
});

let serverSeq = 0;
export const GENERATE = "/api/v1/ai/generate";

/** 假後端：依 method＋path 回應並記錄呼叫。 */
export function fakeBackend(world: World) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input));
    const path = url.pathname;
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    world.calls.push({ method, path, body });

    if (path === "/api/v1/projects/p-1" && method === "GET") return jsonResponse(ok(world.project));
    if (path === "/api/v1/projects/p-1/conversations" && method === "GET") {
      return jsonResponse({ success: true, data: world.conversations, meta: { page: 1, page_size: 100, total: world.conversations.length } });
    }
    if (path === "/api/v1/projects/p-1/conversations" && method === "POST") {
      const created = makeConversation({ id: "c-new", title: body.title, last_message_at: null, message_count: 0, created_at: "2026-12-25T01:00:00Z" });
      world.conversations = [created, ...world.conversations];
      return jsonResponse(ok(created), 201);
    }
    const patchMatch = /^\/api\/v1\/conversations\/([^/]+)$/.exec(path);
    if (patchMatch && method === "PATCH") {
      const current = world.conversations.find((c) => c.id === patchMatch[1])!;
      const next = { ...current, ...body };
      world.conversations = world.conversations.map((c) => (c.id === next.id ? next : c));
      return jsonResponse(ok(next));
    }
    const messagesMatch = /^\/api\/v1\/conversations\/([^/]+)\/messages$/.exec(path);
    if (messagesMatch && method === "GET") {
      const items = world.messages[messagesMatch[1]!] ?? [];
      return jsonResponse({ success: true, data: items, meta: { page: 1, page_size: 100, total: items.length } });
    }
    if (messagesMatch && method === "POST") {
      if (world.failSends > 0) {
        world.failSends -= 1;
        return jsonResponse(errorBody("INTERNAL_ERROR", "伺服器暫時無法處理"), 500);
      }
      serverSeq += 1;
      const created = makeMessage({
        id: `m-server-${serverSeq}`,
        conversation_id: messagesMatch[1],
        content: body.content,
        attachments: (body.attachment_ids as string[]).map((id) => ({
          ...(world.attachments[id] ?? makeAttachment({ id })),
          message_id: `m-server-${serverSeq}`,
        })),
        created_at: "2026-12-25T03:00:00Z",
      });
      world.messages[messagesMatch[1]!] = [...(world.messages[messagesMatch[1]!] ?? []), created];
      return jsonResponse(ok(created), 201);
    }
    if (path === "/api/v1/ai/generate" && method === "POST") {
      if (world.failSends > 0) {
        world.failSends -= 1;
        return jsonResponse(errorBody("INTERNAL_ERROR", "伺服器暫時無法處理"), 500);
      }
      serverSeq += 1;
      const taskId = `t-gen-${serverSeq}`;
      const task = world.tasks.next ?? makeTask({ id: taskId, conversation_id: body.conversation_id });
      const created = makeMessage({
        id: `m-server-${serverSeq}`,
        conversation_id: body.conversation_id,
        content: body.request,
        task_id: task.id,
        attachments: (body.attachment_ids as string[]).map((id) => ({
          ...(world.attachments[id] ?? makeAttachment({ id })),
          message_id: `m-server-${serverSeq}`,
        })),
        created_at: "2026-12-25T03:00:00Z",
      });
      world.messages[body.conversation_id] = [...(world.messages[body.conversation_id] ?? []), created];
      world.tasks[task.id] = task;
      return jsonResponse(
        ok({ task_id: task.id, conversation_id: body.conversation_id, message: created, estimated_steps: 4, task }),
        202,
      );
    }
    const taskMatch = /^\/api\/v1\/ai\/tasks\/([^/]+)$/.exec(path);
    if (taskMatch && method === "GET") {
      const task = world.tasks[taskMatch[1]!];
      return task ? jsonResponse(ok(task)) : jsonResponse(errorBody("NOT_FOUND", "找不到這個任務"), 404);
    }
    const continueMatch = /^\/api\/v1\/ai\/tasks\/([^/]+)\/continue$/.exec(path);
    if (continueMatch && method === "POST") {
      const task = world.tasks[continueMatch[1]!];
      if (!task) return jsonResponse(errorBody("NOT_FOUND", "找不到這個任務"), 404);
      if (world.continueError) {
        const { status, code, message } = world.continueError;
        return jsonResponse(errorBody(code, message), status);
      }
      const result: Record<string, unknown> = { ...(task.result ?? {}), generation_status: "continued" };
      delete result.waiting_reason;
      delete result.waiting_stage;
      const next: AgentTask = { ...task, status: "queued", result };
      world.tasks[task.id] = next;
      return jsonResponse(ok(next), 202);
    }
    const actionMatch = /^\/api\/v1\/ai\/tasks\/([^/]+)\/(cancel|retry|handover)$/.exec(path);
    if (actionMatch && method === "POST") {
      const task = world.tasks[actionMatch[1]!];
      if (!task) return jsonResponse(errorBody("NOT_FOUND", "找不到這個任務"), 404);
      if (world.taskActionError) {
        const { status, code, message } = world.taskActionError;
        return jsonResponse(errorBody(code, message), status);
      }
      const action = actionMatch[2];
      const next: AgentTask =
        action === "cancel"
          ? task.status === "running"
            ? { ...task, cancel_requested: true }
            : { ...task, status: "cancelled", cancel_requested: true }
          : action === "retry"
            ? { ...task, status: "queued", error: null, retry_count: task.retry_count + 1 }
            : { ...task, status: "handed_over", cancel_requested: true };
      world.tasks[task.id] = next;
      return jsonResponse(ok(next), 202);
    }
    if (path === "/api/v1/ai/events/ticket" && method === "POST") {
      serverSeq += 1;
      return jsonResponse(ok({ ticket: `tk-${serverSeq}`, expires_in: 60 }));
    }
    if (path === "/api/v1/projects/p-1/specifications" && method === "GET") {
      const conversation = url.searchParams.get("conversation_id");
      const type = url.searchParams.get("type");
      const matching = world.specs.filter(
        (s) => (!conversation || s.conversation_id === conversation) && (!type || s.document_type === type),
      );
      // 預設（latest）每段對話每種文件只回最新版本
      const latest =
        url.searchParams.get("latest") === "false"
          ? matching
          : matching.filter(
              (s) =>
                !matching.some(
                  (o) =>
                    o.conversation_id === s.conversation_id && o.document_type === s.document_type && o.version > s.version,
                ),
            );
      return jsonResponse(ok(latest));
    }
    const confirmMatch = /^\/api\/v1\/specifications\/([^/]+)\/confirm$/.exec(path);
    if (confirmMatch && method === "POST") {
      const target = world.specs.find((s) => s.id === confirmMatch[1]);
      if (!target) return jsonResponse(errorBody("NOT_FOUND", "找不到這份文件"), 404);
      world.specs = world.specs.map((s) =>
        s.id === target.id
          ? { ...s, status: "confirmed", confirmed_by: "u-1", confirmed_at: "2026-12-25T04:00:00Z" }
          : s.document_type === target.document_type && s.status === "confirmed"
            ? { ...s, status: "superseded" }
            : s,
      );
      const confirmed = world.specs.find((s) => s.id === target.id)!;
      return jsonResponse(ok({ ...(world.specContents[target.id] ?? { content: "", structured: null }), ...confirmed }));
    }
    if (path === "/api/v1/projects/p-1/context" && method === "GET") {
      return world.context
        ? jsonResponse(ok(world.context))
        : jsonResponse(errorBody("NOT_FOUND", "找不到這個專案"), 404);
    }
    if (path === "/api/v1/projects/p-1/context/refresh" && method === "POST" && world.context) {
      world.context = {
        ...world.context,
        summary: world.refreshedSummary ?? world.context.summary,
        updated_at: "2026-12-25T05:00:00Z",
      };
      return jsonResponse(ok(world.context));
    }
    const specMatch = /^\/api\/v1\/specifications\/([^/]+)$/.exec(path);
    if (specMatch && method === "GET") {
      const spec = world.specContents[specMatch[1]!];
      return spec ? jsonResponse(ok(spec)) : jsonResponse(errorBody("NOT_FOUND", "找不到這份文件"), 404);
    }
    return jsonResponse(errorBody("NOT_FOUND", "找不到請求的資源"), 404);
  }) as unknown as typeof fetch;
}

