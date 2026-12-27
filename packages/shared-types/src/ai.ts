/**
 * AI Agent 中心：模型管理與 Agent 列表（任務 #25）。
 * 後端對應：apps/api/app/schemas/ai.py。兩邊欄位必須一致。
 */

/** GET /api/v1/ai/usage 的 data（需 `ai.usage.read`）。月份以 UTC 計。 */
export interface AiUsage {
  /** 例如 `2026-12`。 */
  month: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  /** NT$，僅供顯示。 */
  cost_twd: number;
  budget_twd: number;
  /** cost / budget × 100，小數 1 位；可能超過 100。 */
  budget_percent: number;
  /** 缺價格、成本未計入的成功呼叫數。 */
  unpriced_calls: number;
}

/** GET /api/v1/ai/usage/stages 的每一項：本月依 `llm_calls.metadata.stage` 彙總（需 `ai.usage.read`，#55）。 */
export interface AiStageUsageItem {
  /** requirement、architecture、database、backend、frontend… */
  stage: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  /** NT$，僅供顯示。 */
  cost_twd: number;
}

export interface AiStageUsage {
  month: string;
  /** 依成本由大到小；沒有 stage 的呼叫不列入。 */
  stages: AiStageUsageItem[];
}

/** GET /api/v1/ai/providers 的每一項（需 `agents.read`）。不含 API key。 */
export interface AiProvider {
  name: "anthropic" | "openai" | "local" | (string & {});
  label: string;
  /** false：只預留介面（ADR-0014）。 */
  implemented: boolean;
  /** 是否已設定 API key。 */
  configured: boolean;
  default_model: string | null;
  circuit_open: boolean;
  circuit_retry_after_seconds: number;
}

/** POST /api/v1/ai/providers/{provider}/test 的 data（需 `agents.manage`）。 */
export interface AiProviderTestResult {
  provider: string;
  model: string;
  /** 回應摘要（最多 200 字）。 */
  reply: string;
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  cost_twd: number | null;
  call_id: string;
}

export type AgentStatus = "enabled" | "disabled";

/** GET /api/v1/agents 的每一項（需 `agents.read`）。prompt 與工具在程式碼裡（ADR-0005）。 */
export interface AgentItem {
  id: string;
  /** A01～A12。 */
  code: string;
  name: string;
  agent_type: string;
  model_provider: string;
  model_name: string;
  token_budget: number;
  timeout_seconds: number;
  max_retries: number;
  status: AgentStatus;
  /** false：程式碼尚未實作，不可啟用，也不能調整設定。 */
  implemented: boolean;
  /** true：平台邏輯，不呼叫模型；沒有模型、預算、逾時與重試設定，也不看啟停；PATCH 設定回 409 `AGENT_PLATFORM_LOGIC`。 */
  platform_logic: boolean;
  /** 這個 Agent 負責的工作（程式碼目錄的說明）。 */
  description: string;
  /** 最近 7 日的模型呼叫次數（`llm_calls` 依 agent_code 彙總）。 */
  calls_7d: number;
  /** 最近 7 日成本 NT$，僅供顯示；缺價格的呼叫不計入。 */
  cost_7d_twd: number;
  updated_at: string;
}

/**
 * PATCH /api/v1/agents/{id} 的 body（需 `agents.manage`）。只能改執行設定；
 * prompt 與工具權限由程式碼定義（ADR-0005）。至少要有一個欄位。
 */
export interface AgentUpdate {
  /** 必須在 Anthropic 允許清單內（`GET /agents` 的 `meta.allowed_models`），否則 422。 */
  model_name?: string;
  /** 1～10,000,000。 */
  token_budget?: number;
  /** 1～3600 秒。 */
  timeout_seconds?: number;
  /** 0～10。 */
  max_retries?: number;
}

/** AI Gateway 的錯誤代碼（後端 `ErrorCode.AI_*`）。 */
export const AiErrorCode = {
  AI_BUDGET_EXCEEDED: "AI_BUDGET_EXCEEDED",
  AI_MAX_TOKENS_EXCEEDED: "AI_MAX_TOKENS_EXCEEDED",
  AI_PROVIDER_NOT_CONFIGURED: "AI_PROVIDER_NOT_CONFIGURED",
  AI_PROVIDER_NOT_IMPLEMENTED: "AI_PROVIDER_NOT_IMPLEMENTED",
  AI_CIRCUIT_OPEN: "AI_CIRCUIT_OPEN",
  AI_PROVIDER_RATE_LIMITED: "AI_PROVIDER_RATE_LIMITED",
  AI_PROVIDER_UNAVAILABLE: "AI_PROVIDER_UNAVAILABLE",
  AI_PROVIDER_TIMEOUT: "AI_PROVIDER_TIMEOUT",
  AI_PROVIDER_REJECTED: "AI_PROVIDER_REJECTED",
  /** 本月成本已達上限，`POST /ai/generate` 回 429（#29） */
  AI_MONTHLY_BUDGET_EXCEEDED: "AI_MONTHLY_BUDGET_EXCEEDED",
  /** 任務重新執行次數已達 max_retries，回 409（#29） */
  AI_RETRY_LIMIT_REACHED: "AI_RETRY_LIMIT_REACHED",
} as const;

export type AiErrorCode = (typeof AiErrorCode)[keyof typeof AiErrorCode];
