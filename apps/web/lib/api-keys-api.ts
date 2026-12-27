import type {
  ApiCall,
  ApiKey,
  ApiKeyCreated,
  ApiKeyEnvironment,
  ApiPermissionsData,
  CreateApiKeyRequest,
  ListApiCallsParams,
  OpenApiDocument,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/** 應用對外 API 金鑰（P6-d2 #67）：金鑰、呼叫紀錄、可核發權限碼與 OpenAPI 文件。 */
function request<T>(path: string, init: RequestInit = {}, options?: ApiClientOptions): Promise<ApiResult<T>> {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;
const base = (applicationId: string) => `/api/v1/applications/${enc(applicationId)}`;

export function listApiKeys(applicationId: string, environment?: ApiKeyEnvironment, options?: ApiClientOptions) {
  const query = environment ? `?environment=${environment}` : "";
  return request<ApiKey[]>(`${base(applicationId)}/api-keys${query}`, {}, options);
}

/** 回應的 `secret` 是明文，只出現這一次。 */
export function createApiKey(applicationId: string, body: CreateApiKeyRequest, options?: ApiClientOptions) {
  return request<ApiKeyCreated>(
    `${base(applicationId)}/api-keys`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

export function revokeApiKey(applicationId: string, keyId: string, options?: ApiClientOptions) {
  return request<ApiKey>(
    `${base(applicationId)}/api-keys/${enc(keyId)}/revoke`,
    { method: "POST", body: "{}" },
    options,
  );
}

export function listApiCalls(applicationId: string, params: ListApiCallsParams = {}, options?: ApiClientOptions) {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  if (params.environment) query.set("environment", params.environment);
  if (params.keyId) query.set("key_id", params.keyId);
  if (params.status !== undefined) query.set("status", String(params.status));
  if (params.statusClass) query.set("status_class", params.statusClass);
  if (params.from) query.set("from", params.from);
  if (params.to) query.set("to", params.to);
  return request<ApiCall[]>(`${base(applicationId)}/api-calls?${query.toString()}`, {}, options);
}

export function getApiPermissions(applicationId: string, environment: ApiKeyEnvironment, options?: ApiClientOptions) {
  return request<ApiPermissionsData>(`${base(applicationId)}/api-permissions?environment=${environment}`, {}, options);
}

export function getOpenApiDocument(applicationId: string, environment: ApiKeyEnvironment, options?: ApiClientOptions) {
  return request<OpenApiDocument>(`${base(applicationId)}/openapi.json?environment=${environment}`, {}, options);
}
