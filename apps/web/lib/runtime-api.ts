import type {
  RuntimeApprovalDecision,
  RuntimeApprovalView,
  RuntimeDashboardData,
  RuntimeDeleteResult,
  RuntimeDirectoryDepartment,
  RuntimeDirectoryUser,
  RuntimeEnv,
  RuntimeHistoryEntry,
  RuntimeListMeta,
  RuntimeListQuery,
  RuntimeManifest,
  RuntimeRecord,
  RuntimeRecordValue,
  RuntimeReportData,
  RuntimeReportExportFormat,
  RuntimeReportMeta,
  RuntimeReportQuery,
  RuntimeTransitionResult,
} from "@jb-one/shared-types";

import { authFetch, refreshAccessToken, type ApiClientOptions, type ApiResult } from "./api-client";
import { getAccessToken } from "./auth/session";
import { API_URL, RUNTIME_URL } from "./config";

/**
 * 應用執行服務（apps/runtime，#82）的呼叫：打 `RUNTIME_URL`，帶平台的 access token。
 * runtime 回 401 時 refresh 要打平台 API（`refreshBaseUrl`），不是 runtime。
 */
export function getManifest(
  code: string,
  env: RuntimeEnv,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeManifest>> {
  return authFetch<RuntimeManifest>(`${appPath(code, env)}/manifest`, {}, runtimeOptions(options));
}

function runtimeOptions(options?: ApiClientOptions): ApiClientOptions {
  return { baseUrl: RUNTIME_URL, refreshBaseUrl: API_URL, ...options };
}

/** 正式環境走 `/runtime/prod`、測試環境走 `/runtime/test`；環境由路徑決定，不再帶 `?env=`。 */
function appPath(code: string, env: RuntimeEnv): string {
  return `/runtime/${env === "production" ? "prod" : "test"}/apps/${encodeURIComponent(code)}`;
}

function recordsPath(code: string, env: RuntimeEnv, entity: string): string {
  return `${appPath(code, env)}/entities/${encodeURIComponent(entity)}/records`;
}

function jsonBody(method: string, body: unknown): RequestInit {
  return { method, body: JSON.stringify(body), headers: { "Content-Type": "application/json" } };
}

export type RecordBody = Record<string, RuntimeRecordValue>;
export type RecordsPage = { items: RuntimeRecord[]; meta: RuntimeListMeta };

function listUrl(path: string, params: URLSearchParams): string {
  return params.size ? `${path}?${params}` : path;
}

/** 組列表的 query string：`filter[f]` 可重複，範圍與包含用 `filter[f][gte|lte|contains]`。 */
export function buildListParams(query: RuntimeListQuery): URLSearchParams {
  const params = new URLSearchParams();
  if (query.list_page) params.set("list_page", query.list_page);
  const q = query.q?.trim();
  if (q) params.set("q", q);
  if (query.sort) params.set("sort", query.sort);
  if (query.page) params.set("page", String(query.page));
  if (query.page_size) params.set("page_size", String(query.page_size));
  for (const [field, filter] of Object.entries(query.filters ?? {})) {
    if (Array.isArray(filter)) {
      for (const value of filter) params.append(`filter[${field}]`, value);
      continue;
    }
    for (const op of ["gte", "lte", "contains"] as const) {
      const value = filter[op];
      if (value !== undefined && value !== "") params.append(`filter[${field}][${op}]`, value);
    }
  }
  return params;
}

export async function listRecords(
  code: string,
  env: RuntimeEnv,
  entity: string,
  query: RuntimeListQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<RecordsPage>> {
  const result = await authFetch<RuntimeRecord[]>(
    listUrl(recordsPath(code, env, entity), buildListParams(query)),
    {},
    runtimeOptions(options),
  );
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

export function getRecord(
  code: string,
  env: RuntimeEnv,
  entity: string,
  id: string,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeRecord>> {
  return authFetch<RuntimeRecord>(
    `${recordsPath(code, env, entity)}/${encodeURIComponent(id)}`,
    {},
    runtimeOptions(options),
  );
}

export function createRecord(
  code: string,
  env: RuntimeEnv,
  entity: string,
  body: RecordBody,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeRecord>> {
  return authFetch<RuntimeRecord>(
    `${recordsPath(code, env, entity)}`,
    jsonBody("POST", body),
    runtimeOptions(options),
  );
}

export function updateRecord(
  code: string,
  env: RuntimeEnv,
  entity: string,
  id: string,
  body: RecordBody,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeRecord>> {
  return authFetch<RuntimeRecord>(
    `${recordsPath(code, env, entity)}/${encodeURIComponent(id)}`,
    jsonBody("PATCH", body),
    runtimeOptions(options),
  );
}

export function deleteRecord(
  code: string,
  env: RuntimeEnv,
  entity: string,
  id: string,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeDeleteResult>> {
  return authFetch<RuntimeDeleteResult>(
    `${recordsPath(code, env, entity)}/${encodeURIComponent(id)}`,
    { method: "DELETE" },
    runtimeOptions(options),
  );
}

export function getRecordHistory(
  code: string,
  env: RuntimeEnv,
  entity: string,
  id: string,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeHistoryEntry[]>> {
  return authFetch<RuntimeHistoryEntry[]>(
    `${recordsPath(code, env, entity)}/${encodeURIComponent(id)}/history`,
    {},
    runtimeOptions(options),
  );
}

export function searchDirectoryUsers(
  code: string,
  env: RuntimeEnv,
  query: { q?: string; department_id?: string; limit?: number } = {},
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeDirectoryUser[]>> {
  const params = new URLSearchParams();
  const q = query.q?.trim();
  if (q) params.set("q", q);
  if (query.department_id) params.set("department_id", query.department_id);
  if (query.limit) params.set("limit", String(query.limit));
  return authFetch<RuntimeDirectoryUser[]>(
    `${listUrl(`${appPath(code, env)}/directory/users`, params)}`,
    {},
    runtimeOptions(options),
  );
}

export function listDirectoryDepartments(
  code: string,
  env: RuntimeEnv,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeDirectoryDepartment[]>> {
  return authFetch<RuntimeDirectoryDepartment[]>(
    `${appPath(code, env)}/directory/departments`,
    {},
    runtimeOptions(options),
  );
}

function recordPath(code: string, env: RuntimeEnv, entity: string, id: string): string {
  return `${recordsPath(code, env, entity)}/${encodeURIComponent(id)}`;
}

/** 明細頁的簽核鏈：目前狀態、我能做的動作、每張簽核單（#84）。 */
export function getApprovals(
  code: string,
  env: RuntimeEnv,
  entity: string,
  id: string,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeApprovalView>> {
  return authFetch<RuntimeApprovalView>(`${recordPath(code, env, entity, id)}/approvals`, {}, runtimeOptions(options));
}

export function runTransition(
  code: string,
  env: RuntimeEnv,
  entity: string,
  id: string,
  transition: string,
  body: { comment?: string | null; values?: RecordBody },
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeTransitionResult>> {
  return authFetch<RuntimeTransitionResult>(
    `${recordPath(code, env, entity, id)}/transitions/${encodeURIComponent(transition)}`,
    jsonBody("POST", body),
    runtimeOptions(options),
  );
}

/** 核准或退回目前這一關；退回的 `comment` 必填（後端也會擋）。 */
export function decideApproval(
  code: string,
  env: RuntimeEnv,
  entity: string,
  id: string,
  decision: RuntimeApprovalDecision,
  body: { comment?: string | null },
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeTransitionResult>> {
  return authFetch<RuntimeTransitionResult>(
    `${recordPath(code, env, entity, id)}/approval/${decision}`,
    jsonBody("POST", body),
    runtimeOptions(options),
  );
}

export function getDashboardData(
  code: string,
  env: RuntimeEnv,
  dashboard: string,
  options?: ApiClientOptions,
): Promise<ApiResult<RuntimeDashboardData>> {
  return authFetch<RuntimeDashboardData>(
    `${appPath(code, env)}/dashboards/${encodeURIComponent(dashboard)}`,
    {},
    runtimeOptions(options),
  );
}

// ---- 報表（P6-e #66） ----

/**
 * 組報表的 query string。`range` 與 `from`／`to` 互斥（後端會 422）：有 `range` 就只送 `range`。
 * 空字串視為沒填。
 */
export function buildReportParams(query: RuntimeReportQuery): URLSearchParams {
  const params = new URLSearchParams();
  if (query.range) {
    params.set("range", query.range);
  } else {
    if (query.from) params.set("from", query.from);
    if (query.to) params.set("to", query.to);
  }
  if (query.department_id) params.set("department_id", query.department_id);
  if (query.page) params.set("page", String(query.page));
  if (query.page_size) params.set("page_size", String(query.page_size));
  return params;
}

export type ReportDataPage = { data: RuntimeReportData; meta: RuntimeReportMeta };

/** 報表資料；沒帶日期參數時後端套 DSL 的 `default_range`，實際區間在 `data.parameters`。 */
export async function getReportData(
  code: string,
  env: RuntimeEnv,
  report: string,
  query: RuntimeReportQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<ReportDataPage>> {
  const result = await authFetch<RuntimeReportData>(
    listUrl(`${appPath(code, env)}/reports/${encodeURIComponent(report)}`, buildReportParams(query)),
    {},
    runtimeOptions(options),
  );
  if (!result.ok) return result;
  const meta = result.meta;
  return {
    ...result,
    data: {
      data: result.data,
      meta: {
        total: Number(meta.total ?? result.data.rows.length),
        truncated: meta.truncated === true,
        max_rows: Number(meta.max_rows ?? 0),
        page: Number(meta.page ?? 1),
        page_size: Number(meta.page_size ?? 100),
      },
    },
  };
}

export type ReportDownload =
  | { ok: true; blob: Blob; filename: string; truncated: boolean }
  | { ok: false; status: number | null; code: string | null; message: string };

/** 解析 Content-Disposition：`filename*`（RFC 5987）優先，其次 `filename`，都沒有回 null。 */
export function parseContentDispositionFilename(header: string | null): string | null {
  if (!header) return null;
  const extended = /filename\*\s*=\s*([^;]+)/i.exec(header)?.[1]?.trim();
  if (extended) {
    const value = extended.replace(/^[^']*'[^']*'/, "");
    try {
      return decodeURIComponent(value.replace(/^"|"$/g, ""));
    } catch {
      // 編碼壞掉就退回 filename
    }
  }
  const plain = /(?:^|;)\s*filename\s*=\s*("([^"]*)"|[^;]+)/i.exec(header);
  const name = plain?.[2] ?? plain?.[1]?.trim();
  return name || null;
}

/** 匯出報表（xlsx／pdf）：需要 Bearer 所以不能用 `<a href>`；401 時 refresh 一次再重試。不分頁。 */
export async function downloadReport(
  code: string,
  env: RuntimeEnv,
  report: string,
  format: RuntimeReportExportFormat,
  query: RuntimeReportQuery = {},
  options?: ApiClientOptions,
): Promise<ReportDownload> {
  const merged = runtimeOptions(options);
  const base = (merged.baseUrl ?? RUNTIME_URL).replace(/\/+$/, "");
  const doFetch = merged.fetchImpl ?? fetch;
  const params = buildReportParams({ ...query, page: undefined, page_size: undefined });
  params.set("format", format);
  const url = `${base}${appPath(code, env)}/reports/${encodeURIComponent(report)}/export?${params}`;
  const send = () => {
    const token = getAccessToken();
    return doFetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {}, cache: "no-store" });
  };
  try {
    let response = await send();
    if (response.status === 401 && (await refreshAccessToken({ ...merged, baseUrl: merged.refreshBaseUrl ?? merged.baseUrl }))) {
      response = await send();
    }
    if (!response.ok) {
      let errorCode: string | null = null;
      let message = `匯出失敗（${response.status}）`;
      try {
        const body = (await response.json()) as { error?: { code?: string; message?: string } };
        errorCode = body.error?.code ?? null;
        if (body.error?.message) message = body.error.message;
      } catch {
        // 不是 JSON 錯誤格式就用預設訊息
      }
      return { ok: false, status: response.status, code: errorCode, message };
    }
    const filename =
      parseContentDispositionFilename(response.headers.get("Content-Disposition")) ??
      `${report}.${format}`;
    return {
      ok: true,
      blob: await response.blob(),
      filename,
      truncated: response.headers.get("X-Report-Truncated") === "true",
    };
  } catch (error) {
    return { ok: false, status: null, code: null, message: error instanceof Error ? error.message : "無法連線到後端" };
  }
}

/** 觸發瀏覽器下載一個 Blob。 */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
