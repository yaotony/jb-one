import type {
  ApiError,
  ApiErrorBody,
  ApiSuccess,
  DependencyCheck,
  ReadyStatus,
} from "@jb-one/shared-types";

import { API_URL } from "./config";

/**
 * 統一處理後端 `{success, data, meta}`／`{success: false, error}`。
 * 不丟例外：呼叫端用 `result.ok` 與 `result.kind` 分辨四種結果。
 */
export type ApiResult<T> =
  | { ok: true; status: number; data: T; meta: Record<string, unknown> }
  | { ok: false; kind: "http"; status: number; error: ApiErrorBody }
  | { ok: false; kind: "network"; message: string }
  | { ok: false; kind: "invalid-response"; status: number; message: string };

export interface ApiClientOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isApiSuccess(value: unknown): value is ApiSuccess<unknown> {
  return isRecord(value) && value.success === true && "data" in value;
}

function isApiError(value: unknown): value is ApiError {
  return (
    isRecord(value) &&
    value.success === false &&
    isRecord(value.error) &&
    typeof value.error.code === "string" &&
    typeof value.error.message === "string"
  );
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
  options: ApiClientOptions = {},
): Promise<ApiResult<T>> {
  const baseUrl = (options.baseUrl ?? API_URL).replace(/\/+$/, "");
  const doFetch = options.fetchImpl ?? fetch;

  let response: Response;
  try {
    response = await doFetch(`${baseUrl}${path}`, {
      ...init,
      headers: { Accept: "application/json", ...init.headers },
      cache: "no-store",
    });
  } catch (error) {
    return {
      ok: false,
      kind: "network",
      message: error instanceof Error ? error.message : "無法連線到後端",
    };
  }

  let body: unknown;
  try {
    body = await response.json();
  } catch {
    return {
      ok: false,
      kind: "invalid-response",
      status: response.status,
      message: "後端回應不是 JSON",
    };
  }

  if (isApiError(body)) {
    const error = { ...body.error, details: Array.isArray(body.error.details) ? body.error.details : [] };
    return { ok: false, kind: "http", status: response.status, error };
  }
  if (response.ok && isApiSuccess(body)) {
    return {
      ok: true,
      status: response.status,
      data: body.data as T,
      meta: isRecord(body.meta) ? body.meta : {},
    };
  }
  return {
    ok: false,
    kind: "invalid-response",
    status: response.status,
    message: "後端回應格式不符合 {success, data|error}",
  };
}

export function getReady(options?: ApiClientOptions): Promise<ApiResult<ReadyStatus>> {
  return apiFetch<ReadyStatus>("/health/ready", {}, options);
}

/** 503 的 `error.details` 是逐項 DependencyCheck；格式不符的項目略過。 */
export function toDependencyChecks(details: unknown[]): DependencyCheck[] {
  return details.filter(
    (item): item is DependencyCheck =>
      isRecord(item) &&
      typeof item.name === "string" &&
      (item.status === "ok" || item.status === "error"),
  ).map((item) => ({
    name: item.name,
    status: item.status,
    latency_ms: typeof item.latency_ms === "number" ? item.latency_ms : null,
    error: typeof item.error === "string" ? item.error : null,
  }));
}
