import type {
  AlertRuleChange,
  AlertRulePatch,
  AlertRule,
  AlertSilence,
  AlertSilenceCreate,
  EventTicket,
  IncidentActionRequest,
  IncidentActionResult,
  IncidentAssignRequest,
  IncidentDiagnoseRequest,
  IncidentDiagnoseResult,
  IncidentDetail,
  IncidentEvent,
  IncidentItem,
  IncidentSeverity,
  IncidentStatus,
  IncidentStreamEvent,
  IncidentStreamEventType,
  OpsOverview,
  OpsReportDetail,
  OpsReportItem,
  GenerateReportRequest,
  ReportPeriodType,
  OpsSettings,
  OpsSettingsUpdate,
  PageMeta,
  RemediationActionItem,
} from "@jb-one/shared-types";

import { authFetch, refreshAccessToken, type ApiClientOptions, type ApiResult } from "./api-client";
import { getAccessToken } from "./auth/session";
import { API_URL } from "./config";
import type { EventSourceFactory, EventSourceLike } from "./tasks-api";

/**
 * 維運中心 API（#56）：異常紀錄、告警規則、靜音時段、系統監控彙總、異常 SSE。
 * 後端對應 `docs/API_SPEC.md` 的〈異常紀錄與告警〉；一律走 `authFetch`（帶 Bearer、401 時 refresh）。
 */

const enc = encodeURIComponent;

function jsonFetch<T>(path: string, init: RequestInit = {}, options: ApiClientOptions = {}) {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const post = (body?: unknown): RequestInit => ({
  method: "POST",
  ...(body === undefined ? {} : { body: JSON.stringify(body) }),
});

export const getOpsOverview = (options?: ApiClientOptions) =>
  jsonFetch<OpsOverview>("/api/v1/ops/overview", {}, options);

// ---- 異常紀錄 ----

export interface ListIncidentsQuery {
  page?: number;
  pageSize?: number;
  severity?: IncidentSeverity | "";
  status?: IncidentStatus | "";
  service?: string;
  applicationId?: string;
  /** ISO 8601；`last_seen` ≥ from */
  from?: string;
  /** ISO 8601；`first_seen` ≤ to */
  to?: string;
}

export type IncidentsPage = { items: IncidentItem[]; meta: PageMeta };

export async function listIncidents(
  query: ListIncidentsQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<IncidentsPage>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 20));
  if (query.severity) params.set("severity", query.severity);
  if (query.status) params.set("status", query.status);
  if (query.service) params.set("service", query.service);
  if (query.applicationId) params.set("application_id", query.applicationId);
  if (query.from) params.set("from", query.from);
  if (query.to) params.set("to", query.to);
  const result = await jsonFetch<IncidentItem[]>(`/api/v1/ops/incidents?${params}`, {}, options);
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

export const getIncident = (id: string, options?: ApiClientOptions) =>
  jsonFetch<IncidentDetail>(`/api/v1/ops/incidents/${enc(id)}`, {}, options);

export const listIncidentEvents = (id: string, options?: ApiClientOptions) =>
  jsonFetch<IncidentEvent[]>(`/api/v1/ops/incidents/${enc(id)}/events`, {}, options);

export type IncidentAction = "acknowledge" | "escalate" | "resolve" | "false-positive";

/** 確認、轉人工、解決、誤報（可帶備註）。非法轉換回 409。 */
export const transitionIncident = (
  id: string,
  action: IncidentAction,
  note?: string,
  options?: ApiClientOptions,
) =>
  jsonFetch<IncidentDetail>(
    `/api/v1/ops/incidents/${enc(id)}/${action}`,
    post(note ? { note } : undefined),
    options,
  );

export const assignIncident = (id: string, body: IncidentAssignRequest, options?: ApiClientOptions) =>
  jsonFetch<IncidentDetail>(`/api/v1/ops/incidents/${enc(id)}/assign`, post(body), options);

export const addIncidentNote = (id: string, note: string, options?: ApiClientOptions) =>
  jsonFetch<IncidentEvent>(`/api/v1/ops/incidents/${enc(id)}/notes`, post({ note }), options);

/** 請 Maintenance Agent（A12）診斷（202）；409＝A12 未啟用、已在診斷中或已關閉。 */
export const diagnoseIncident = (id: string, body: IncidentDiagnoseRequest = {}, options?: ApiClientOptions) =>
  jsonFetch<IncidentDiagnoseResult>(`/api/v1/ops/incidents/${enc(id)}/diagnose`, post(body), options);

/** 人工執行白名單修復；依回傳 `action.status` 判斷結果，非白名單代碼回 400。 */
export const executeIncidentAction = (id: string, body: IncidentActionRequest, options?: ApiClientOptions) =>
  jsonFetch<IncidentActionResult>(`/api/v1/ops/incidents/${enc(id)}/actions`, post(body), options);

export const listIncidentActions = (id: string, options?: ApiClientOptions) =>
  jsonFetch<RemediationActionItem[]>(`/api/v1/ops/incidents/${enc(id)}/actions`, {}, options);

// ---- 維運設定（自動修復總開關、白名單動作） ----

export const getOpsSettings = (options?: ApiClientOptions) =>
  jsonFetch<OpsSettings>("/api/v1/ops/settings", {}, options);

export const updateOpsSettings = (body: OpsSettingsUpdate, options?: ApiClientOptions) =>
  jsonFetch<OpsSettings>("/api/v1/ops/settings", { method: "PUT", body: JSON.stringify(body) }, options);

// ---- 告警規則與靜音 ----

export const listAlertRules = (options?: ApiClientOptions) =>
  jsonFetch<AlertRule[]>("/api/v1/ops/alert-rules", {}, options);

export const patchAlertRule = (code: string, body: AlertRulePatch, options?: ApiClientOptions) =>
  jsonFetch<AlertRuleChange>(
    `/api/v1/ops/alert-rules/${enc(code)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    options,
  );

export const setAlertRuleEnabled = (code: string, enabled: boolean, options?: ApiClientOptions) =>
  jsonFetch<AlertRuleChange>(
    `/api/v1/ops/alert-rules/${enc(code)}/${enabled ? "enable" : "disable"}`,
    post(),
    options,
  );

export const createSilence = (body: AlertSilenceCreate, options?: ApiClientOptions) =>
  jsonFetch<AlertSilence>("/api/v1/ops/silences", post(body), options);

export const deleteSilence = (id: string, options?: ApiClientOptions) =>
  jsonFetch<AlertSilence>(`/api/v1/ops/silences/${enc(id)}`, { method: "DELETE" }, options);

// ---- SSE ----

export const createOpsEventTicket = (options?: ApiClientOptions) =>
  jsonFetch<EventTicket>("/api/v1/ops/events/ticket", post(), options);

export const INCIDENT_STREAM_TYPES: IncidentStreamEventType[] = [
  "incident.created",
  "incident.updated",
  "incident.action",
];

export interface IncidentEventsOptions extends ApiClientOptions {
  /** 只看這一筆異常（`incident_id=`）；沒給就是全域串流 */
  incidentId?: string;
  /** 預設用瀏覽器的 EventSource；沒有（例如測試環境）時不連線。 */
  eventSource?: EventSourceFactory;
  /** 重連等待的最短與最長毫秒數（指數退避） */
  retryDelayMs?: number;
  maxRetryDelayMs?: number;
}

export function incidentEventsUrl(
  ticket: string,
  lastEventId: number | null,
  incidentId?: string,
  baseUrl?: string,
) {
  const query = new URLSearchParams({ ticket });
  if (lastEventId !== null) query.set("last_event_id", String(lastEventId));
  if (incidentId) query.set("incident_id", incidentId);
  const base = (baseUrl ?? API_URL).replace(/\/+$/, "");
  return `${base}/api/v1/ops/incidents/events?${query}`;
}

function defaultFactory(): EventSourceFactory | null {
  if (typeof window === "undefined" || typeof window.EventSource === "undefined") return null;
  return (url) => new window.EventSource(url) as unknown as EventSourceLike;
}

/**
 * 訂閱異常事件。與 `subscribeProjectEvents` 同一套做法：EventSource 不能帶 Authorization，
 * 每次連線前先用 `POST /ops/events/ticket` 換一次性 ticket；出錯時自己關掉、換新 ticket、
 * 帶 `last_event_id` 以指數退避重連（伺服器從資料庫補發）。回傳取消訂閱的函式。
 */
export function subscribeIncidentEvents(
  onEvent: (event: IncidentStreamEvent) => void,
  options: IncidentEventsOptions = {},
): () => void {
  const factory = options.eventSource ?? defaultFactory();
  if (!factory) return () => {};
  const minDelay = options.retryDelayMs ?? 1000;
  const maxDelay = options.maxRetryDelayMs ?? 30000;
  let lastEventId: number | null = null;
  let source: EventSourceLike | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let delay = minDelay;
  let closed = false;

  const schedule = () => {
    if (closed) return;
    timer = setTimeout(() => void connect(), delay);
    delay = Math.min(delay * 2, maxDelay);
  };

  const connect = async () => {
    timer = null;
    if (closed) return;
    const ticket = await createOpsEventTicket(options);
    if (closed) return;
    if (!ticket.ok) {
      schedule();
      return;
    }
    const current = factory(incidentEventsUrl(ticket.data.ticket, lastEventId, options.incidentId, options.baseUrl));
    source = current;
    current.onopen = () => {
      delay = minDelay;
    };
    current.onerror = () => {
      current.close();
      if (source === current) source = null;
      schedule();
    };
    for (const type of INCIDENT_STREAM_TYPES) {
      current.addEventListener(type, (message) => {
        let event: IncidentStreamEvent;
        try {
          event = JSON.parse(message.data) as IncidentStreamEvent;
        } catch {
          return;
        }
        if (typeof event.id === "number") {
          if (lastEventId !== null && event.id <= lastEventId) return;
          lastEventId = event.id;
        }
        delay = minDelay;
        onEvent(event);
      });
    }
  };

  void connect();
  return () => {
    closed = true;
    if (timer) clearTimeout(timer);
    source?.close();
    source = null;
  };
}

// ---- 維運報告（#59） ----

export interface ListOpsReportsQuery {
  page?: number;
  pageSize?: number;
  periodType?: ReportPeriodType | "";
}

export type OpsReportsPage = { items: OpsReportItem[]; meta: PageMeta };

export async function listOpsReports(
  query: ListOpsReportsQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<OpsReportsPage>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 20));
  if (query.periodType) params.set("period_type", query.periodType);
  const result = await jsonFetch<OpsReportItem[]>(`/api/v1/ops/reports?${params.toString()}`, {}, options);
  if (!result.ok) return result;
  return { ...result, data: { items: result.data, meta: result.meta as unknown as PageMeta } };
}

export const getOpsReport = (id: string, options?: ApiClientOptions) =>
  jsonFetch<OpsReportDetail>(`/api/v1/ops/reports/${enc(id)}`, {}, options);

export const generateOpsReport = (body: GenerateReportRequest, options?: ApiClientOptions) =>
  jsonFetch<OpsReportDetail>("/api/v1/ops/reports/generate", post(body), options);

export type PdfDownload =
  | { ok: true; blob: Blob; filename: string }
  | { ok: false; message: string };

/** 下載報告 PDF：端點需要 Bearer，所以不能用 `<a href>`；401 時 refresh 一次再重試。 */
export async function downloadOpsReportPdf(id: string, options: ApiClientOptions = {}): Promise<PdfDownload> {
  const base = (options.baseUrl ?? API_URL).replace(/\/+$/, "");
  const doFetch = options.fetchImpl ?? fetch;
  const send = () => {
    const token = getAccessToken();
    return doFetch(`${base}/api/v1/ops/reports/${enc(id)}/pdf`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      cache: "no-store",
    });
  };
  try {
    let response = await send();
    if (response.status === 401 && (await refreshAccessToken(options))) response = await send();
    if (!response.ok) {
      return { ok: false, message: response.status === 403 ? "沒有權限下載這份報告" : `下載失敗（${response.status}）` };
    }
    return { ok: true, blob: await response.blob(), filename: `ops-report-${id.slice(0, 8)}.pdf` };
  } catch (error) {
    return { ok: false, message: error instanceof Error ? error.message : "無法連線到後端" };
  }
}
