import type {
  AutomationCatalog,
  DeactivateMeta,
  DisableAllResult,
  FlowConfirm,
  FlowCreate,
  FlowData,
  FlowStatus,
  FlowUpdate,
  PageMeta,
  RunData,
  RunStatus,
  VersionCreate,
  VersionData,
  VersionDetail,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/**
 * 自動化中心的 API（工作流程、排程管理；#62）。一律走 `authFetch`。
 * 啟用失敗回 502 `N8N_SYNC_FAILED`／503 `N8N_NOT_CONFIGURED`，畫面直接顯示後端訊息。
 */

const jsonBody = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

const flowUrl = (id: string) => `/api/v1/automation-flows/${encodeURIComponent(id)}`;

export interface ListFlowsQuery {
  page?: number;
  pageSize?: number;
  projectId?: string;
  status?: FlowStatus | "";
  triggerEventType?: string;
  hasSchedule?: boolean;
}

export type FlowsPage = { items: FlowData[]; meta: PageMeta & { schedule_timezone: string } };

export const getAutomationCatalog = (options?: ApiClientOptions): Promise<ApiResult<AutomationCatalog>> =>
  authFetch<AutomationCatalog>("/api/v1/automation/catalog", {}, options);

export async function listFlows(query: ListFlowsQuery = {}, options?: ApiClientOptions): Promise<ApiResult<FlowsPage>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 20));
  if (query.projectId) params.set("project_id", query.projectId);
  if (query.status) params.set("status", query.status);
  if (query.triggerEventType) params.set("trigger_event_type", query.triggerEventType);
  if (query.hasSchedule !== undefined) params.set("has_schedule", String(query.hasSchedule));
  const result = await authFetch<FlowData[]>(`/api/v1/automation-flows?${params}`, {}, options);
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
        schedule_timezone: typeof meta.schedule_timezone === "string" ? meta.schedule_timezone : "Asia/Taipei",
      },
    },
  };
}

export const getFlow = (id: string, options?: ApiClientOptions): Promise<ApiResult<FlowData>> =>
  authFetch<FlowData>(flowUrl(id), {}, options);

export const createFlow = (
  projectId: string,
  body: FlowCreate,
  options?: ApiClientOptions,
): Promise<ApiResult<FlowData>> =>
  authFetch<FlowData>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/automation-flows`,
    jsonBody("POST", body),
    options,
  );

export const updateFlow = (id: string, body: FlowUpdate, options?: ApiClientOptions): Promise<ApiResult<FlowData>> =>
  authFetch<FlowData>(flowUrl(id), jsonBody("PATCH", body), options);

export const deleteFlow = (id: string, options?: ApiClientOptions): Promise<ApiResult<{ message: string }>> =>
  authFetch<{ message: string }>(flowUrl(id), { method: "DELETE" }, options);

export const activateFlow = (id: string, options?: ApiClientOptions): Promise<ApiResult<FlowData>> =>
  authFetch<FlowData>(`${flowUrl(id)}/activate`, { method: "POST" }, options);

/** AI 產生的流程逐條確認啟用；需要外部連線時帶 `connections`（連線 key → 外部連線 id）。 */
export const confirmFlow = (
  id: string,
  connections?: FlowConfirm["connections"],
  options?: ApiClientOptions,
): Promise<ApiResult<FlowData>> =>
  authFetch<FlowData>(`${flowUrl(id)}/confirm`, jsonBody("POST", connections ? { connections } : {}), options);

/** 平台先停；`meta.n8n_synced=false` 時 n8n 那邊沒停成功（流程在平台已不會再收到事件）。 */
export async function deactivateFlow(
  id: string,
  options?: ApiClientOptions,
): Promise<ApiResult<{ flow: FlowData; meta: DeactivateMeta }>> {
  const result = await authFetch<FlowData>(`${flowUrl(id)}/deactivate`, { method: "POST" }, options);
  if (!result.ok) return result;
  return {
    ...result,
    data: {
      flow: result.data,
      meta: {
        n8n_synced: result.meta.n8n_synced !== false,
        n8n_error: typeof result.meta.n8n_error === "string" ? result.meta.n8n_error : null,
      },
    },
  };
}

export const listVersions = (id: string, options?: ApiClientOptions): Promise<ApiResult<VersionData[]>> =>
  authFetch<VersionData[]>(`${flowUrl(id)}/versions`, {}, options);

export const getVersion = (id: string, version: number, options?: ApiClientOptions): Promise<ApiResult<VersionDetail>> =>
  authFetch<VersionDetail>(`${flowUrl(id)}/versions/${version}`, {}, options);

export const createVersion = (
  id: string,
  body: VersionCreate,
  options?: ApiClientOptions,
): Promise<ApiResult<VersionDetail>> => authFetch<VersionDetail>(`${flowUrl(id)}/versions`, jsonBody("POST", body), options);

export async function listRuns(
  id: string,
  query: { page?: number; pageSize?: number; status?: RunStatus | "" } = {},
  options?: ApiClientOptions,
): Promise<ApiResult<{ items: RunData[]; meta: PageMeta }>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 20));
  if (query.status) params.set("status", query.status);
  const result = await authFetch<RunData[]>(`${flowUrl(id)}/runs?${params}`, {}, options);
  if (!result.ok) return result;
  return {
    ...result,
    data: {
      items: result.data,
      meta: {
        page: Number(result.meta.page ?? 1),
        page_size: Number(result.meta.page_size ?? 20),
        total: Number(result.meta.total ?? 0),
      },
    },
  };
}

export const rerunFlowRun = (runId: string, options?: ApiClientOptions): Promise<ApiResult<RunData>> =>
  authFetch<RunData>(`/api/v1/automation/runs/${encodeURIComponent(runId)}/rerun`, { method: "POST" }, options);

export const disableAllFlows = (projectId: string, options?: ApiClientOptions): Promise<ApiResult<DisableAllResult>> =>
  authFetch<DisableAllResult>(
    `/api/v1/projects/${encodeURIComponent(projectId)}/automation-flows/disable-all`,
    { method: "POST" },
    options,
  );
