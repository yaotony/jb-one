import type {
  CreateSecurityExceptionRequest,
  ListSecurityFindingsParams,
  SecurityException,
  SecurityFinding,
  SecurityScan,
  SecuritySettings,
  UpdateSecuritySettingsRequest,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/** Security Scan 閘門的 API 呼叫（P5-c #74）：一律走 `authFetch`，401 時 refresh 一次再重試。 */
function request<T>(path: string, init: RequestInit = {}, options?: ApiClientOptions): Promise<ApiResult<T>> {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;

/** 一次建置的 finding（嚴重度高到低）；看不到這個建置回 404。 */
export function listBuildFindings(buildId: string, options?: ApiClientOptions) {
  return request<SecurityFinding[]>(`/api/v1/builds/${enc(buildId)}/findings`, {}, options);
}

/** 全平台 finding（新到舊，依應用可見性過濾）。 */
export function listSecurityFindings(params: ListSecurityFindingsParams = {}, options?: ApiClientOptions) {
  const query = new URLSearchParams();
  if (params.applicationId) query.set("application_id", params.applicationId);
  if (params.severity) query.set("severity", params.severity);
  if (params.tool) query.set("tool", params.tool);
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 50));
  return request<SecurityFinding[]>(`/api/v1/security/findings?${query.toString()}`, {}, options);
}

/** 目前的門檻（登入即可讀）。 */
export function getSecuritySettings(options?: ApiClientOptions) {
  return request<SecuritySettings>("/api/v1/security/settings", {}, options);
}

/** 修改門檻；需 `security.manage`，否則 403。 */
export function updateSecuritySettings(body: UpdateSecuritySettingsRequest, options?: ApiClientOptions) {
  return request<SecuritySettings>(
    "/api/v1/security/settings",
    { method: "PUT", body: JSON.stringify(body) },
    options,
  );
}

/** 例外清單（含已撤銷與已到期）；需 `security.manage`。 */
export function listSecurityExceptions(applicationId?: string, options?: ApiClientOptions) {
  const query = applicationId ? `?application_id=${enc(applicationId)}` : "";
  return request<SecurityException[]>(`/api/v1/security/exceptions${query}`, {}, options);
}

/** 新增例外：到期日必須在未來且不超過 90 天，理由必填，否則 422；回 201。 */
export function createSecurityException(body: CreateSecurityExceptionRequest, options?: ApiClientOptions) {
  return request<SecurityException>(
    "/api/v1/security/exceptions",
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

/** 撤銷例外（不實際刪除）；已撤銷回 409。 */
export function revokeSecurityException(id: string, options?: ApiClientOptions) {
  return request<SecurityException>(`/api/v1/security/exceptions/${enc(id)}`, { method: "DELETE" }, options);
}

/** 每個程式碼服務最近一次結束的建置的掃描結果（登入即可，依應用可見性過濾）。 */
export function listSecurityScans(options?: ApiClientOptions) {
  return request<SecurityScan[]>("/api/v1/security/scans", {}, options);
}
