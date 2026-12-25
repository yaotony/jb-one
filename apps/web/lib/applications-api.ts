import type {
  AppRoleAssignmentsData,
  AppVersionDetail,
  AppVersionSummary,
  Application,
  DeploymentSummary,
  ListApplicationsParams,
  ReplaceAppRoleAssignmentsRequest,
  UpdateApplicationRequest,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/** 應用程式中心的 API 呼叫（P3-b #81）：一律走 `authFetch`，401 時 refresh 一次再重試。 */
function request<T>(path: string, init: RequestInit = {}, options?: ApiClientOptions): Promise<ApiResult<T>> {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;

export function listApplications(params: ListApplicationsParams = {}, options?: ApiClientOptions) {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  if (params.q?.trim()) query.set("q", params.q.trim());
  if (params.departmentId) query.set("department_id", params.departmentId);
  if (params.status) query.set("status", params.status);
  if (params.mine === true) query.set("mine", "true");
  return request<Application[]>(`/api/v1/applications?${query.toString()}`, {}, options);
}

export function getApplication(id: string, options?: ApiClientOptions) {
  return request<Application>(`/api/v1/applications/${enc(id)}`, {}, options);
}

export function getProjectApplication(projectId: string, options?: ApiClientOptions) {
  return request<Application>(`/api/v1/projects/${enc(projectId)}/application`, {}, options);
}

export function updateApplication(id: string, body: UpdateApplicationRequest, options?: ApiClientOptions) {
  return request<Application>(
    `/api/v1/applications/${enc(id)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    options,
  );
}

function pageQuery(page?: number): string {
  return page === undefined ? "" : `?page=${page}`;
}

export function listAppVersions(id: string, page?: number, options?: ApiClientOptions) {
  return request<AppVersionSummary[]>(`/api/v1/applications/${enc(id)}/versions${pageQuery(page)}`, {}, options);
}

export function getAppVersion(versionId: string, options?: ApiClientOptions) {
  return request<AppVersionDetail>(`/api/v1/app-versions/${enc(versionId)}`, {}, options);
}

export function listDeployments(id: string, page?: number, options?: ApiClientOptions) {
  return request<DeploymentSummary[]>(`/api/v1/applications/${enc(id)}/deployments${pageQuery(page)}`, {}, options);
}

export function getRoleAssignments(id: string, options?: ApiClientOptions) {
  return request<AppRoleAssignmentsData>(`/api/v1/applications/${enc(id)}/role-assignments`, {}, options);
}

export function replaceRoleAssignments(
  id: string,
  body: ReplaceAppRoleAssignmentsRequest,
  options?: ApiClientOptions,
) {
  return request<AppRoleAssignmentsData>(
    `/api/v1/applications/${enc(id)}/role-assignments`,
    { method: "PUT", body: JSON.stringify(body) },
    options,
  );
}
