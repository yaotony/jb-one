import type {
  AddProjectMemberRequest,
  CreateProjectRequest,
  DashboardSummary,
  Project,
  ProjectMember,
  ProjectStatus,
  UpdateProjectRequest,
} from "@jb-one/shared-types";

import { getAccessToken } from "./access-token";
import { apiFetch, type ApiClientOptions, type ApiResult } from "./api-client";

export interface AuthedClientOptions extends ApiClientOptions {
  /** 預設取 `lib/access-token.ts` 的值；測試可直接傳入。 */
  getAccessToken?: () => string | null;
}

function authedFetch<T>(
  path: string,
  init: RequestInit = {},
  options: AuthedClientOptions = {},
): Promise<ApiResult<T>> {
  const token = (options.getAccessToken ?? getAccessToken)();
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  return apiFetch<T>(path, { ...init, headers }, { baseUrl: options.baseUrl, fetchImpl: options.fetchImpl });
}

export interface ListProjectsParams {
  status?: ProjectStatus;
  page?: number;
  pageSize?: number;
  includeArchived?: boolean;
}

export function listProjects(params: ListProjectsParams = {}, options?: AuthedClientOptions) {
  const query = new URLSearchParams();
  if (params.status) query.set("status", params.status);
  if (params.includeArchived) query.set("include_archived", "true");
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  return authedFetch<Project[]>(`/api/v1/projects?${query.toString()}`, {}, options);
}

export function createProject(body: CreateProjectRequest, options?: AuthedClientOptions) {
  return authedFetch<Project>("/api/v1/projects", { method: "POST", body: JSON.stringify(body) }, options);
}

export function getProject(id: string, options?: AuthedClientOptions) {
  return authedFetch<Project>(`/api/v1/projects/${encodeURIComponent(id)}`, {}, options);
}

export function updateProject(id: string, body: UpdateProjectRequest, options?: AuthedClientOptions) {
  return authedFetch<Project>(
    `/api/v1/projects/${encodeURIComponent(id)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    options,
  );
}

/** DELETE 是封存（status=archived），不是真的刪除。 */
export function archiveProject(id: string, options?: AuthedClientOptions) {
  return authedFetch<Project>(`/api/v1/projects/${encodeURIComponent(id)}`, { method: "DELETE" }, options);
}

export function listMembers(id: string, options?: AuthedClientOptions) {
  return authedFetch<ProjectMember[]>(`/api/v1/projects/${encodeURIComponent(id)}/members`, {}, options);
}

export function addMember(id: string, body: AddProjectMemberRequest, options?: AuthedClientOptions) {
  return authedFetch<ProjectMember>(
    `/api/v1/projects/${encodeURIComponent(id)}/members`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

export function removeMember(id: string, userId: string, options?: AuthedClientOptions) {
  return authedFetch<{ message: string }>(
    `/api/v1/projects/${encodeURIComponent(id)}/members/${encodeURIComponent(userId)}`,
    { method: "DELETE" },
    options,
  );
}

export function getDashboardSummary(options?: AuthedClientOptions) {
  return authedFetch<DashboardSummary>("/api/v1/dashboard/summary", {}, options);
}

/** 把失敗結果轉成給使用者看的一句話（含怎麼辦）。 */
export function describeFailure(result: Extract<ApiResult<unknown>, { ok: false }>): string {
  if (result.kind === "network") return `無法連線到後端（${result.message}），請確認後端已啟動後重試。`;
  if (result.kind === "invalid-response") return result.message;
  if (result.status === 401) return "登入已失效，請重新登入後再試。";
  if (result.status === 403) return `沒有權限：${result.error.message}`;
  return result.error.message;
}
