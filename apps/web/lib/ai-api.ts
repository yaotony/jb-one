import type { AgentItem, AgentUpdate, AiProvider, AiProviderTestResult, AiUsage } from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/**
 * AI Agent 中心的 API（模型管理、Agent 列表；任務 #25）。
 * 一律走 `authFetch`：自動帶 Bearer，401 時 refresh 一次再重試。
 */

export const getAiUsage = (options?: ApiClientOptions): Promise<ApiResult<AiUsage>> =>
  authFetch<AiUsage>("/api/v1/ai/usage", {}, options);

export const listAiProviders = (options?: ApiClientOptions): Promise<ApiResult<AiProvider[]>> =>
  authFetch<AiProvider[]>("/api/v1/ai/providers", {}, options);

/** 經 AI Gateway 送固定測試訊息「請回覆 OK」；會產生一筆模型呼叫紀錄與成本。 */
export const testAiProvider = (
  provider: string,
  options?: ApiClientOptions,
): Promise<ApiResult<AiProviderTestResult>> =>
  authFetch<AiProviderTestResult>(
    `/api/v1/ai/providers/${encodeURIComponent(provider)}/test`,
    { method: "POST" },
    options,
  );

export const listAgents = (options?: ApiClientOptions): Promise<ApiResult<AgentItem[]>> =>
  authFetch<AgentItem[]>("/api/v1/agents", {}, options);

/** `GET /agents` 的 `meta.allowed_models`：Anthropic 模型允許清單。 */
export const agentAllowedModels = (meta: Record<string, unknown>): string[] =>
  Array.isArray(meta.allowed_models)
    ? meta.allowed_models.filter((item): item is string => typeof item === "string")
    : [];

const jsonBody = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** 只能改執行設定（模型、Token 預算、逾時、最大重試）；沒有建立 Agent 的端點（ADR-0005）。 */
export const updateAgent = (
  id: string,
  body: AgentUpdate,
  options?: ApiClientOptions,
): Promise<ApiResult<AgentItem>> =>
  authFetch<AgentItem>(`/api/v1/agents/${encodeURIComponent(id)}`, jsonBody("PATCH", body), options);

/** 未實作的 Agent 啟用會回 409。 */
export const setAgentEnabled = (
  id: string,
  enabled: boolean,
  options?: ApiClientOptions,
): Promise<ApiResult<AgentItem>> =>
  authFetch<AgentItem>(
    `/api/v1/agents/${encodeURIComponent(id)}/${enabled ? "enable" : "disable"}`,
    { method: "POST" },
    options,
  );
