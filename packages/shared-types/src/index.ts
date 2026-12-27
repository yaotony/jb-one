/**
 * 前後端共用型別。
 * 後端對應：apps/api/app/schemas/common.py、health.py、auth.py。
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
  UNAUTHORIZED: "UNAUTHORIZED",
  FORBIDDEN: "FORBIDDEN",
  INVALID_CREDENTIALS: "INVALID_CREDENTIALS",
  INVALID_CURRENT_PASSWORD: "INVALID_CURRENT_PASSWORD",
  RATE_LIMITED: "RATE_LIMITED",
  NOT_FOUND: "NOT_FOUND",
  METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
  HTTP_ERROR: "HTTP_ERROR",
  SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
  INTERNAL_ERROR: "INTERNAL_ERROR",
  /** 應用 repo（Gitea）：尚未設定 Gitea、建立失敗（#47） */
  GIT_NOT_CONFIGURED: "GIT_NOT_CONFIGURED",
  GIT_PROVISION_FAILED: "GIT_PROVISION_FAILED",
  /** Application DSL 驗證失敗（#81）；`details` 是 `{path, code, message}`，path 為 JSON 路徑。 */
  DSL_INVALID: "DSL_INVALID",
  // 自動化流程（#62；說明見 automation.ts 的 AutomationErrorCode）
  AUTOMATION_NODE_NOT_ALLOWED: "AUTOMATION_NODE_NOT_ALLOWED",
  AUTOMATION_DEFINITION_INVALID: "AUTOMATION_DEFINITION_INVALID",
  AUTOMATION_CONNECTION_REQUIRED: "AUTOMATION_CONNECTION_REQUIRED",
  N8N_SYNC_FAILED: "N8N_SYNC_FAILED",
  N8N_NOT_CONFIGURED: "N8N_NOT_CONFIGURED",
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

// ---- 登入（後端 schemas/auth.py） ----

/** POST /api/v1/auth/login 的請求。`identifier` 是員工編號或 email。 */
export interface LoginRequest {
  identifier: string;
  password: string;
}

/** POST /api/v1/auth/login、/auth/refresh 的 data；refresh token 只在 httpOnly cookie，不在 body。 */
export interface TokenData {
  access_token: string;
  token_type: "bearer";
  /** access token 有效秒數。 */
  expires_in: number;
}

/** POST /api/v1/auth/change-password 的請求。新密碼 12～128 字元。 */
export interface ChangePasswordRequest {
  current_password: string;
  new_password: string;
}

export interface DepartmentSummary {
  id: string;
  code: string;
  name: string;
}

export interface RoleSummary {
  code: string;
  name: string;
}

/** GET /api/v1/auth/me 的 data。 */
export interface MeData {
  id: string;
  employee_no: string;
  username: string;
  email: string;
  status: string;
  password_login_enabled: boolean;
  sso_bound: boolean;
  department: DepartmentSummary;
  roles: RoleSummary[];
  permissions: string[];
}

/** POST /auth/logout、/auth/change-password 的 data。 */
export interface MessageData {
  message: string;
}

export * from "./projects";
export * from "./admin";
export * from "./audit";
export * from "./ai";
export * from "./conversations";
export * from "./tasks";
export * from "./applications";
export * from "./api-keys";
export * from "./releases";
export * from "./code-services";
export * from "./security";
export * from "./qa";
export * from "./integrations";
export * from "./runtime";
export * from "./knowledge";
export * from "./automation";

// Application DSL（#87）：名稱較泛用（App、Role、Page…），以命名空間匯出避免和平台型別混淆
export * as Dsl from "./application-dsl";
export type { ApplicationDsl } from "./application-dsl";
export * from "./incidents";
export * from "./ops-reports";
export * from "./notifications";
