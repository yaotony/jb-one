/**
 * 應用對外 API 金鑰、呼叫紀錄、可核發權限碼與 OpenAPI 文件（P6-d2 #67）。
 * 後端對應：apps/api/app/schemas/api_keys.py、app/api/v1/app_api_keys.py。
 */

import type { UserRef } from "./projects";

export type ApiKeyEnvironment = "test" | "production";
/** `active`：可用；`revoked`：已撤銷；`expired`：已過期。 */
export type ApiKeyStatus = "active" | "revoked" | "expired";
export type ApiKeyAction = "read" | "create" | "update" | "delete";

/** 一把金鑰（沒有明文與雜湊）。 */
export interface ApiKey {
  id: string;
  application_id: string;
  environment: ApiKeyEnvironment;
  name: string;
  /** 金鑰開頭，辨識用，例如 `jbk_test_AbCd1234`。 */
  key_prefix: string;
  /** 權限碼 `<實體>:<動作>`。 */
  permissions: string[];
  rate_limit_per_minute: number;
  expires_at: string | null;
  status: ApiKeyStatus;
  created_at: string;
  created_by: UserRef | null;
  revoked_at: string | null;
  revoked_by: UserRef | null;
  last_used_at: string | null;
}

/** `POST /applications/{id}/api-keys`。 */
export interface CreateApiKeyRequest {
  environment: ApiKeyEnvironment;
  name: string;
  /** update、delete 要同時有同一個實體的 read。 */
  permissions: string[];
  /** 1～3000，預設 60。 */
  rate_limit_per_minute?: number;
  /** ISO 8601；null 或省略＝不過期；必須是未來、最多兩年內。 */
  expires_at?: string | null;
}

/** 建立的回應：`secret` 是明文，只出現這一次。 */
export interface ApiKeyCreated {
  key: ApiKey;
  secret: string;
}

export interface ApiKeyRef {
  id: string;
  name: string;
  key_prefix: string;
}

/** `GET /applications/{id}/api-calls` 的一筆。 */
export interface ApiCall {
  id: string;
  key: ApiKeyRef;
  environment: ApiKeyEnvironment;
  occurred_at: string;
  method: string;
  /** 不含 query string。 */
  path: string;
  status: number;
  duration_ms: number;
  source_ip: string | null;
  request_id: string | null;
}

export interface ListApiCallsParams {
  page?: number;
  pageSize?: number;
  environment?: ApiKeyEnvironment;
  keyId?: string;
  status?: number;
  statusClass?: "2xx" | "3xx" | "4xx" | "5xx";
  /** ISO 8601（含）。 */
  from?: string;
  /** ISO 8601（不含）。 */
  to?: string;
}

export interface ApiPermissionOption {
  code: string;
  entity: string;
  entity_name: string;
  action: ApiKeyAction;
}

/** `GET /applications/{id}/api-permissions?environment=`。 */
export interface ApiPermissionsData {
  environment: ApiKeyEnvironment;
  /** 這個環境目前的版本號；還沒部署是 null（`options` 是空的）。 */
  version: number | null;
  options: ApiPermissionOption[];
}

/** `GET /applications/{id}/openapi.json?environment=` 的 `data`：OpenAPI 3.1 文件（只列出用到的欄位）。 */
export interface OpenApiDocument {
  openapi: string;
  info: { title: string; version: string; description?: string };
  servers: { url: string; description?: string }[];
  tags?: { name: string; description?: string }[];
  paths: Record<string, Record<string, unknown>>;
  components: Record<string, unknown>;
  [key: string]: unknown;
}
