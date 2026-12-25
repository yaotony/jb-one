import type {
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

import { apiFetch, type ApiClientOptions, type ApiResult } from "./api-client";
import { API_URL } from "./config";

/**
 * 使用者、部門、角色管理 API 的呼叫函式（規格書 6.3）。
 *
 * access token 由登入流程（另一張票）提供：登入完成後呼叫 `setAccessTokenProvider`，
 * 之後這裡的每個請求都會帶 `Authorization: Bearer`。沒有 token 時照常送出，由後端回 401。
 */
let accessTokenProvider: () => string | null = () => null;

export function setAccessTokenProvider(provider: () => string | null): void {
  accessTokenProvider = provider;
}

function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const token = accessTokenProvider();
  return token ? { Authorization: `Bearer ${token}`, ...extra } : extra;
}

function request<T>(
  path: string,
  init: RequestInit,
  options?: ApiClientOptions,
): Promise<ApiResult<T>> {
  return apiFetch<T>(
    path,
    { ...init, credentials: "include", headers: authHeaders(init.headers as Record<string, string>) },
    options,
  );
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

/** 刪除成功回 204 沒有本文，所以不走 apiFetch 的 JSON 解析。 */
export async function deleteRole(id: string): Promise<ApiResult<null>> {
  try {
    const response = await fetch(`${API_URL}/api/v1/roles/${id}`, {
      method: "DELETE",
      credentials: "include",
      headers: authHeaders({ Accept: "application/json" }),
      cache: "no-store",
    });
    if (response.status === 204) return { ok: true, status: 204, data: null, meta: {} };
    const body: unknown = await response.json().catch(() => null);
    const error = (body as { error?: { code?: string; message?: string; details?: unknown[] } } | null)?.error;
    if (error && typeof error.code === "string" && typeof error.message === "string") {
      return {
        ok: false,
        kind: "http",
        status: response.status,
        error: { code: error.code, message: error.message, details: error.details ?? [] },
      };
    }
    return { ok: false, kind: "invalid-response", status: response.status, message: "後端回應格式不符" };
  } catch (error) {
    return {
      ok: false,
      kind: "network",
      message: error instanceof Error ? error.message : "無法連線到後端",
    };
  }
}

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
