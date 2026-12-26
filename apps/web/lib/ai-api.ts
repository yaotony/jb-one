import type {
  AgentItem,
  AgentUpdate,
  AiProvider,
  AiProviderTestResult,
  AiStageUsage,
  AiUsage,
  PageMeta,
  TaskExecution,
  TaskListItem,
  TaskListSort,
  TaskStatus,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/**
 * AI Agent 中心的 API（模型管理、Agent 列表；任務 #25）。
 * 一律走 `authFetch`：自動帶 Bearer，401 時 refresh 一次再重試。
 */

export const getAiUsage = (options?: ApiClientOptions): Promise<ApiResult<AiUsage>> =>
  authFetch<AiUsage>("/api/v1/ai/usage", {}, options);

/** 本月依 `llm_calls.metadata.stage` 彙總的成本分項（#55）。 */
export const getAiStageUsage = (options?: ApiClientOptions): Promise<ApiResult<AiStageUsage>> =>
  authFetch<AiStageUsage>("/api/v1/ai/usage/stages", {}, options);

export const listAiProviders = (options?: ApiClientOptions): Promise<ApiResult<AiProvider[]>> =>
  authFetch<AiProvider[]>("/api/v1/ai/providers", {}, options);

/** 經 AI Gateway 送固定測試訊息「請回覆 OK」；會產生一筆模型呼叫紀錄與成本。 */
export const testAiProvider = (
  provider: string,
  options?: ApiClientOptions,
): Promise<ApiResult<AiProviderTestResult>> =>
  authFetch<AiProviderTestResult>(
    `/api/v1/ai/providers/${encodeURIComponent(provider)}/test`,
    { method: "POST" },
    options,
  );

export const listAgents = (options?: ApiClientOptions): Promise<ApiResult<AgentItem[]>> =>
  authFetch<AgentItem[]>("/api/v1/agents", {}, options);

/** `GET /agents` 的 `meta.allowed_models`：Anthropic 模型允許清單。 */
export const agentAllowedModels = (meta: Record<string, unknown>): string[] =>
  Array.isArray(meta.allowed_models)
    ? meta.allowed_models.filter((item): item is string => typeof item === "string")
    : [];

const jsonBody = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** 只能改執行設定（模型、Token 預算、逾時、最大重試）；沒有建立 Agent 的端點（ADR-0005）。 */
export const updateAgent = (
  id: string,
  body: AgentUpdate,
  options?: ApiClientOptions,
): Promise<ApiResult<AgentItem>> =>
  authFetch<AgentItem>(`/api/v1/agents/${encodeURIComponent(id)}`, jsonBody("PATCH", body), options);

/** 未實作的 Agent 啟用會回 409。 */
export const setAgentEnabled = (
  id: string,
  enabled: boolean,
  options?: ApiClientOptions,
): Promise<ApiResult<AgentItem>> =>
  authFetch<AgentItem>(
    `/api/v1/agents/${encodeURIComponent(id)}/${enabled ? "enable" : "disable"}`,
    { method: "POST" },
    options,
  );

// ---- 任務管理（AI Agent 中心 › 任務管理，#31） ----

export interface ListTasksQuery {
  page?: number;
  pageSize?: number;
  sort?: TaskListSort;
  descending?: boolean;
  status?: TaskStatus | "";
  projectId?: string;
  agentCode?: string;
  /** 建立時間起迄（ISO 8601，含） */
  from?: string;
  to?: string;
}

export type TasksPage = { items: TaskListItem[]; meta: PageMeta };

/** 全部父任務（`ai.tasks.manage` 或 `agents.read`）；預設新的在前。 */
export async function listTasks(
  query: ListTasksQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<TasksPage>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 20));
  params.set("sort", `${query.descending === false ? "" : "-"}${query.sort ?? "created_at"}`);
  if (query.status) params.set("status", query.status);
  if (query.projectId) params.set("project_id", query.projectId);
  if (query.agentCode) params.set("agent_code", query.agentCode);
  if (query.from) params.set("from", query.from);
  if (query.to) params.set("to", query.to);
  const result = await authFetch<TaskListItem[]>(`/api/v1/ai/tasks?${params}`, {}, options);
  if (!result.ok) return result;
  const meta = result.meta;
  return {
    ...result,
    data: {
      items: result.data,
      meta: {
        page: Number(meta.page ?? 1),
        page_size: Number(meta.page_size ?? 20),
        total: Number(meta.total ?? 0),
      },
    },
  };
}

/** 任務明細頁表頭（專案、發起人、目前階段、Token、成本）；`id` 可為父任務或子任務。 */
export const getTaskOverview = (id: string, options?: ApiClientOptions): Promise<ApiResult<TaskListItem>> =>
  authFetch<TaskListItem>(`/api/v1/ai/tasks/${encodeURIComponent(id)}/overview`, {}, options);

/** 每次執行的日誌（發起人或管理者；後端已遮蔽金鑰與遮罩前原文）。 */
export const getTaskLogs = (id: string, options?: ApiClientOptions): Promise<ApiResult<TaskExecution[]>> =>
  authFetch<TaskExecution[]>(`/api/v1/ai/tasks/${encodeURIComponent(id)}/logs`, {}, options);
