/**
 * 前後端共用型別。
 * 後端對應：apps/api/app/schemas/common.py、apps/api/app/schemas/health.py。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 */

// ---- 統一回應格式（規格書 6.1） ----

/** 成功回應：`{success: true, data, meta}`。 */
export interface ApiSuccess<T> {
  success: true;
  data: T;
  meta: Record<string, unknown>;
}

/** 錯誤代碼常數，與後端 `ErrorCode` 一致。 */
export const ErrorCode = {
  VALIDATION_ERROR: "VALIDATION_ERROR",
  NOT_FOUND: "NOT_FOUND",
  METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
  HTTP_ERROR: "HTTP_ERROR",
  SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
  INTERNAL_ERROR: "INTERNAL_ERROR",
} as const;

export type ErrorCode = (typeof ErrorCode)[keyof typeof ErrorCode];

/** 錯誤本體（後端 `ErrorBody`）。 */
export interface ApiErrorBody {
  code: ErrorCode | (string & {});
  message: string;
  details: unknown[];
}

/** 失敗回應：`{success: false, error: {code, message, details}}`。 */
export interface ApiError {
  success: false;
  error: ApiErrorBody;
}

export type ApiResponse<T> = ApiSuccess<T> | ApiError;

// ---- 健康檢查（後端 schemas/health.py） ----

export type CheckStatus = "ok" | "error";

export type DependencyName = "database" | "redis";

export interface DependencyCheck {
  name: DependencyName;
  status: CheckStatus;
  latency_ms: number | null;
  error: string | null;
}

/** GET /health/live 的 data。 */
export interface LiveStatus {
  status: "alive";
}

/** GET /health/ready 的 data；任何一項失敗時後端回 503 與 ApiError（details 為 DependencyCheck[]）。 */
export interface ReadyStatus {
  status: "ready";
  checks: DependencyCheck[];
}

/** GET /health 的 data。 */
export interface HealthStatus extends ReadyStatus {
  version: string;
  environment: string;
}

export * from "./projects";
