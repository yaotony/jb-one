import type {
  ConnectionCreate,
  ConnectionItem,
  ConnectionTestResult,
  ConnectionUpdate,
  ListConnectionsQuery,
  MessageData,
  Project,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";
import { listProjects } from "./projects-api";

/**
 * 外部連線管理 API（自動化中心 › API 整合，#61）。
 * 一律走 `authFetch`：自動帶 Bearer，401 時 refresh 一次再重試。
 * 憑證只能寫入：沒有任何讀出憑證的函式；內部 resolve 端點（HMAC）也不在前端呼叫。
 */

const BASE = "/api/v1/integrations/connections";

const jsonBody = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export function listConnections(
  query: ListConnectionsQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<ConnectionItem[]>> {
  const params = new URLSearchParams();
  if (query.type) params.set("type", query.type);
  if (query.status) params.set("status", query.status);
  if (query.projectId) params.set("project_id", query.projectId);
  const suffix = params.size > 0 ? `?${params}` : "";
  return authFetch<ConnectionItem[]>(`${BASE}${suffix}`, {}, options);
}

export const getConnection = (id: string, options?: ApiClientOptions): Promise<ApiResult<ConnectionItem>> =>
  authFetch<ConnectionItem>(`${BASE}/${encodeURIComponent(id)}`, {}, options);

export const createConnection = (
  body: ConnectionCreate,
  options?: ApiClientOptions,
): Promise<ApiResult<ConnectionItem>> => authFetch<ConnectionItem>(BASE, jsonBody("POST", body), options);

export const updateConnection = (
  id: string,
  body: ConnectionUpdate,
  options?: ApiClientOptions,
): Promise<ApiResult<ConnectionItem>> =>
  authFetch<ConnectionItem>(`${BASE}/${encodeURIComponent(id)}`, jsonBody("PATCH", body), options);

/** 硬刪除：憑證一併銷毀、無法復原。 */
export const deleteConnection = (id: string, options?: ApiClientOptions): Promise<ApiResult<MessageData>> =>
  authFetch<MessageData>(`${BASE}/${encodeURIComponent(id)}`, { method: "DELETE" }, options);

/** 測試失敗也是 200（`ok: false` 加原因）；停用中的連線也可以測試。 */
export const testConnection = (
  id: string,
  options?: ApiClientOptions,
): Promise<ApiResult<ConnectionTestResult>> =>
  authFetch<ConnectionTestResult>(`${BASE}/${encodeURIComponent(id)}/test`, { method: "POST" }, options);

const PROJECT_PAGE_SIZE = 100;

/** 逐頁抓到 `meta.total` 為止的全部 Project（允許清單與篩選用）。 */
export async function listAllProjects(options?: ApiClientOptions): Promise<ApiResult<Project[]>> {
  const items: Project[] = [];
  for (let page = 1; ; page += 1) {
    const result = await listProjects({ page, pageSize: PROJECT_PAGE_SIZE }, options);
    if (!result.ok) return result;
    items.push(...result.data);
    const total = Number(result.meta.total ?? items.length);
    if (result.data.length === 0 || items.length >= total) return { ...result, data: items };
  }
}
