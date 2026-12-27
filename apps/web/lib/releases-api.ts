import type {
  CreateReleaseRequest,
  DeploymentSummary,
  ListReleasesParams,
  ProductionRollbackRequest,
  Release,
  ReleaseDecisionRequest,
  ReleaseDetail,
  ReleasePreview,
  RollbackPreview,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions } from "./api-client";

/** 發布申請與兩段核准、正式環境手動回復的 API 呼叫（P5-e2 #77）：一律走 `authFetch`。 */
function request<T>(path: string, init: RequestInit = {}, options?: ApiClientOptions) {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;

export function getReleasePreview(applicationId: string, versionId: string, options?: ApiClientOptions) {
  const query = new URLSearchParams({ version_id: versionId });
  return request<ReleasePreview>(
    `/api/v1/applications/${enc(applicationId)}/releases/preview?${query.toString()}`,
    {},
    options,
  );
}

export function createRelease(applicationId: string, body: CreateReleaseRequest, options?: ApiClientOptions) {
  return request<ReleaseDetail>(
    `/api/v1/applications/${enc(applicationId)}/releases`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

export function listApplicationReleases(applicationId: string, page = 1, pageSize = 20, options?: ApiClientOptions) {
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  return request<Release[]>(`/api/v1/applications/${enc(applicationId)}/releases?${query.toString()}`, {}, options);
}

export function listReleases(params: ListReleasesParams = {}, options?: ApiClientOptions) {
  const query = new URLSearchParams();
  if (params.status) query.set("status", params.status);
  if (params.applicationId) query.set("application_id", params.applicationId);
  if (params.awaitingMe === true) query.set("awaiting_me", "true");
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  return request<Release[]>(`/api/v1/releases?${query.toString()}`, {}, options);
}

export function getRelease(id: string, options?: ApiClientOptions) {
  return request<ReleaseDetail>(`/api/v1/releases/${enc(id)}`, {}, options);
}

export function approveRelease(id: string, body: ReleaseDecisionRequest = {}, options?: ApiClientOptions) {
  return request<ReleaseDetail>(
    `/api/v1/releases/${enc(id)}/approve`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

/** 退回：`comment` 必填。 */
export function rejectRelease(id: string, body: { comment: string }, options?: ApiClientOptions) {
  return request<ReleaseDetail>(
    `/api/v1/releases/${enc(id)}/reject`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

export function cancelRelease(id: string, options?: ApiClientOptions) {
  return request<ReleaseDetail>(`/api/v1/releases/${enc(id)}/cancel`, { method: "POST" }, options);
}

export function getRollbackPreview(applicationId: string, toVersionId: string, options?: ApiClientOptions) {
  const query = new URLSearchParams({ to: toVersionId });
  return request<RollbackPreview>(
    `/api/v1/applications/${enc(applicationId)}/environments/production/rollback-preview?${query.toString()}`,
    {},
    options,
  );
}

/** 手動回復正式環境（202）：回的是部署摘要；`reason` 必填。 */
export function rollbackProduction(applicationId: string, body: ProductionRollbackRequest, options?: ApiClientOptions) {
  return request<DeploymentSummary>(
    `/api/v1/applications/${enc(applicationId)}/environments/production/rollback`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}
