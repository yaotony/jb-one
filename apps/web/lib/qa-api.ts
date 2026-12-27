import type {
  CreateQaRunRequest,
  ListQaRunsParams,
  QaPassRate,
  QaRun,
  QaRunDetail,
  QaRunLog,
  QaTestCase,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/** QA 自動測試的 API 呼叫（P5-b1 #75）：一律走 `authFetch`，401 時 refresh 一次再重試。 */
function request<T>(path: string, init: RequestInit = {}, options?: ApiClientOptions): Promise<ApiResult<T>> {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;

/** 觸發 QA（202）；`version_id` 省略代表目前測試版本。 */
export function createQaRun(applicationId: string, body: CreateQaRunRequest = {}, options?: ApiClientOptions) {
  return request<QaRun>(
    `/api/v1/applications/${enc(applicationId)}/qa/runs`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

export function cancelQaRun(runId: string, options?: ApiClientOptions) {
  return request<QaRun>(`/api/v1/qa/runs/${enc(runId)}/cancel`, { method: "POST" }, options);
}

/** 應用的 QA 執行，新到舊。 */
export function listApplicationQaRuns(
  applicationId: string,
  params: { page?: number; pageSize?: number } = {},
  options?: ApiClientOptions,
) {
  const query = new URLSearchParams({ page: String(params.page ?? 1), page_size: String(params.pageSize ?? 20) });
  return request<QaRun[]>(`/api/v1/applications/${enc(applicationId)}/qa/runs?${query.toString()}`, {}, options);
}

export function getQaRun(runId: string, options?: ApiClientOptions) {
  return request<QaRunDetail>(`/api/v1/qa/runs/${enc(runId)}`, {}, options);
}

/** 完整日誌的結尾（太長時 `truncated`）。 */
export function getQaRunLog(runId: string, options?: ApiClientOptions) {
  return request<QaRunLog>(`/api/v1/qa/runs/${enc(runId)}/logs`, {}, options);
}

export function listQaTestCases(applicationId: string, versionId?: string, options?: ApiClientOptions) {
  const query = versionId ? `?version_id=${enc(versionId)}` : "";
  return request<QaTestCase[]>(`/api/v1/applications/${enc(applicationId)}/test-cases${query}`, {}, options);
}

/** 全平台（依可見性過濾）最近的 QA 執行；`meta.pass_rates` 是各應用最近 30 天的通過率。 */
export function listQaRuns(params: ListQaRunsParams = {}, options?: ApiClientOptions) {
  const query = new URLSearchParams();
  if (params.applicationId) query.set("application_id", params.applicationId);
  if (params.status) query.set("status", params.status);
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  return request<QaRun[]>(`/api/v1/qa/runs?${query.toString()}`, {}, options);
}

/** 從 `listQaRuns` 的 `meta` 取出通過率清單（格式不符回空陣列）。 */
export function passRatesFromMeta(meta: Record<string, unknown>): QaPassRate[] {
  return Array.isArray(meta.pass_rates) ? (meta.pass_rates as QaPassRate[]) : [];
}
