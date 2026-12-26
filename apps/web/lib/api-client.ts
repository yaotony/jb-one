import type {
  ApiError,
  ApiErrorBody,
  ApiSuccess,
  DependencyCheck,
  MeData,
  MessageData,
  ReadyStatus,
  TokenData,
} from "@jb-one/shared-types";

import { API_URL } from "./config";
import { clearSession, getAccessToken, setAccessToken } from "./auth/session";

/**
 * 統一處理後端 `{success, data, meta}`／`{success: false, error}`。
 * 不丟例外：呼叫端用 `result.ok` 與 `result.kind` 分辨四種結果。
 */
export type ApiResult<T> =
  | { ok: true; status: number; data: T; meta: Record<string, unknown> }
  | { ok: false; kind: "http"; status: number; error: ApiErrorBody; retryAfter?: number }
  | { ok: false; kind: "network"; message: string }
  | { ok: false; kind: "invalid-response"; status: number; message: string };

export interface ApiClientOptions {
  baseUrl?: string;
  /**
   * 401 時 refresh 要打的位址，預設同 `baseUrl`。呼叫別的服務（如 runtime）時要指到平台 API，
   * 因為 refresh 端點與 httpOnly cookie 都在平台 API。
   */
  refreshBaseUrl?: string;
  fetchImpl?: typeof fetch;
  /** refresh 失敗、登入已失效時呼叫；預設導向 /login（或 `setSessionExpiredHandler` 註冊的處理器）。 */
  onSessionExpired?: () => void;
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
    const retryAfter = Number(response.headers.get("Retry-After"));
    return {
      ok: false,
      kind: "http",
      status: response.status,
      error,
      ...(Number.isFinite(retryAfter) && retryAfter > 0 ? { retryAfter } : {}),
    };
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

// ---- 需要登入的呼叫：自動帶 access token、401 時 refresh 一次再重試 ----

let sessionExpiredHandler: (() => void) | null = null;

/** AuthProvider 註冊：登入失效時更新畫面狀態並導向 /login。 */
export function setSessionExpiredHandler(handler: (() => void) | null): void {
  sessionExpiredHandler = handler;
}

function defaultSessionExpired(): void {
  if (typeof window === "undefined") return;
  const { pathname, search } = window.location;
  const here = `${pathname}${search}`;
  window.location.assign(
    pathname === "/login" || pathname.startsWith("/login/") ? "/login" : `/login?next=${encodeURIComponent(here)}`,
  );
}

function expireSession(options: ApiClientOptions): void {
  clearSession();
  (options.onSessionExpired ?? sessionExpiredHandler ?? defaultSessionExpired)();
}

let refreshInFlight: Promise<boolean> | null = null;

/**
 * 用 httpOnly refresh cookie 換新的 access token。同時只送一個請求：
 * refresh token 每次輪替，併發兩次會被後端當成重用而撤銷整條登入鏈。
 * 失敗時清掉登入狀態並通知導向 /login。
 */
export function refreshAccessToken(options: ApiClientOptions = {}): Promise<boolean> {
  refreshInFlight ??= (async () => {
    const result = await apiFetch<TokenData>(
      "/api/v1/auth/refresh",
      { method: "POST", credentials: "include" },
      options,
    );
    if (result.ok) {
      setAccessToken(result.data.access_token);
      return true;
    }
    expireSession(options);
    return false;
  })().finally(() => {
    refreshInFlight = null;
  });
  return refreshInFlight;
}

export async function authFetch<T>(
  path: string,
  init: RequestInit = {},
  options: ApiClientOptions = {},
): Promise<ApiResult<T>> {
  const send = () => {
    const token = getAccessToken();
    return apiFetch<T>(
      path,
      { ...init, headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...init.headers } },
      options,
    );
  };

  const first = await send();
  if (first.ok || first.kind !== "http" || first.status !== 401) return first;
  const refreshOptions = { ...options, baseUrl: options.refreshBaseUrl ?? options.baseUrl };
  if (!(await refreshAccessToken(refreshOptions))) return first;
  return send();
}

// ---- 登入相關端點 ----

export async function login(
  identifier: string,
  password: string,
  options?: ApiClientOptions,
): Promise<ApiResult<TokenData>> {
  const result = await apiFetch<TokenData>(
    "/api/v1/auth/login",
    {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ identifier, password }),
    },
    options,
  );
  if (result.ok) setAccessToken(result.data.access_token);
  return result;
}

export function getMe(options?: ApiClientOptions): Promise<ApiResult<MeData>> {
  return authFetch<MeData>("/api/v1/auth/me", {}, options);
}

/** 登出：不論後端回什麼，本機狀態一定清掉。 */
export async function logout(options?: ApiClientOptions): Promise<ApiResult<MessageData>> {
  const result = await apiFetch<MessageData>(
    "/api/v1/auth/logout",
    { method: "POST", credentials: "include" },
    options,
  );
  clearSession();
  return result;
}
