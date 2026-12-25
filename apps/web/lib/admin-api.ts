import type {
  AuditLogItem,
  DepartmentCreate,
  DepartmentItem,
  DepartmentUpdate,
  ImportResult,
  PageMeta,
  PermissionItem,
  RoleCreate,
  RoleItem,
  UserCreate,
  UserItem,
  UserSortKey,
  UserStatus,
  UserUpdate,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/**
 * 使用者、部門、角色管理 API 的呼叫函式（規格書 6.3）。
 * 一律走 `authFetch`：自動帶 Bearer，401 時 refresh 一次再重試。
 */
function request<T>(
  path: string,
  init: RequestInit,
  options?: ApiClientOptions,
): Promise<ApiResult<T>> {
  return authFetch<T>(path, init, options);
}

function jsonBody(method: string, body: unknown): RequestInit {
  return { method, body: JSON.stringify(body), headers: { "Content-Type": "application/json" } };
}

export interface ListUsersQuery {
  page?: number;
  pageSize?: number;
  sort?: UserSortKey;
  descending?: boolean;
  q?: string;
  departmentId?: string;
  status?: UserStatus | "";
}

export type UsersPage = { items: UserItem[]; meta: PageMeta };

function toPageMeta(meta: Record<string, unknown>): PageMeta {
  return {
    page: Number(meta.page ?? 1),
    page_size: Number(meta.page_size ?? 20),
    total: Number(meta.total ?? 0),
  };
}

export async function listUsers(
  query: ListUsersQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<UsersPage>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 20));
  if (query.sort) params.set("sort", `${query.descending ? "-" : ""}${query.sort}`);
  if (query.q?.trim()) params.set("q", query.q.trim());
  if (query.departmentId) params.set("department_id", query.departmentId);
  if (query.status) params.set("status", query.status);
  const result = await request<UserItem[]>(`/api/v1/users?${params}`, {}, options);
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, meta: toPageMeta(result.meta) } };
}

export const createUser = (body: UserCreate, options?: ApiClientOptions) =>
  request<UserItem>("/api/v1/users", jsonBody("POST", body), options);

export const updateUser = (id: string, body: UserUpdate, options?: ApiClientOptions) =>
  request<UserItem>(`/api/v1/users/${id}`, jsonBody("PATCH", body), options);

export const unbindSso = (id: string, options?: ApiClientOptions) =>
  request<UserItem>(`/api/v1/users/${id}/unbind-sso`, { method: "POST" }, options);

/** 請求本文直接是 CSV 文字（後端不用 multipart）。 */
export const importUsers = (csvText: string, options?: ApiClientOptions) =>
  request<ImportResult>(
    "/api/v1/users/import",
    { method: "POST", body: csvText, headers: { "Content-Type": "text/csv" } },
    options,
  );

export const listDepartments = (options?: ApiClientOptions) =>
  request<DepartmentItem[]>("/api/v1/departments", {}, options);

export const createDepartment = (body: DepartmentCreate, options?: ApiClientOptions) =>
  request<DepartmentItem>("/api/v1/departments", jsonBody("POST", body), options);

export const updateDepartment = (id: string, body: DepartmentUpdate, options?: ApiClientOptions) =>
  request<DepartmentItem>(`/api/v1/departments/${id}`, jsonBody("PATCH", body), options);

export const listRoles = (options?: ApiClientOptions) =>
  request<RoleItem[]>("/api/v1/roles", {}, options);

export const listPermissions = (options?: ApiClientOptions) =>
  request<PermissionItem[]>("/api/v1/permissions", {}, options);

export const createRole = (body: RoleCreate, options?: ApiClientOptions) =>
  request<RoleItem>("/api/v1/roles", jsonBody("POST", body), options);

export const updateRole = (id: string, name: string, options?: ApiClientOptions) =>
  request<RoleItem>(`/api/v1/roles/${id}`, jsonBody("PATCH", { name }), options);

export const setRolePermissions = (id: string, codes: string[], options?: ApiClientOptions) =>
  request<RoleItem>(
    `/api/v1/roles/${id}/permissions`,
    jsonBody("POST", { permission_codes: codes }),
    options,
  );

export const deleteRole = (id: string, options?: ApiClientOptions) =>
  request<{ message: string }>(`/api/v1/roles/${id}`, { method: "DELETE" }, options);

/** 把失敗結果轉成給使用者看的訊息（說發生什麼）。 */
export function describeFailure(result: Extract<ApiResult<unknown>, { ok: false }>): string {
  if (result.kind === "http") {
    if (result.status === 401) return "登入已失效，請重新登入。";
    if (result.status === 403 && !result.error.message) return "沒有執行此操作的權限。";
    return result.error.message;
  }
  if (result.kind === "network") return `無法連線到後端：${result.message}`;
  return result.message;
}

export interface ListAuditLogsQuery {
  page?: number;
  pageSize?: number;
  /** ISO 8601 */
  from?: string;
  to?: string;
  userId?: string;
  /** 前綴比對，例如 `auth.` */
  action?: string;
  resourceType?: string;
  requestId?: string;
}

export type AuditLogsPage = { items: AuditLogItem[]; meta: PageMeta };

export async function listAuditLogs(
  query: ListAuditLogsQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<AuditLogsPage>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 50));
  if (query.from) params.set("from", query.from);
  if (query.to) params.set("to", query.to);
  if (query.userId) params.set("user_id", query.userId);
  if (query.action) params.set("action", query.action);
  if (query.resourceType?.trim()) params.set("resource_type", query.resourceType.trim());
  if (query.requestId?.trim()) params.set("request_id", query.requestId.trim());
  const result = await request<AuditLogItem[]>(`/api/v1/audit-logs?${params}`, {}, options);
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, meta: toPageMeta(result.meta) } };
}

export const listAuditActions = (options?: ApiClientOptions) =>
  request<string[]>("/api/v1/audit-logs/actions", {}, options);
