/**
 * QA 自動測試（P5-b1 #75）。
 * 後端對應：apps/api 的 QA 路由與 schemas；兩邊欄位必須一致，改任何一邊都要同步另一邊。
 */

export type QaRunStatus = "queued" | "running" | "passed" | "failed" | "cancelled" | "error";
export type QaCaseType = "api" | "permission" | "workflow" | "unit" | "e2e";
export type QaResultStatus = "passed" | "failed" | "error" | "skipped";

export interface QaCounts {
  total: number;
  passed: number;
  failed: number;
  error: number;
  skipped: number;
}

export interface QaSummary extends QaCounts {
  by_type: Partial<Record<QaCaseType, QaCounts>>;
  /** 最多 20 筆 */
  failed_cases: { title: string; type: QaCaseType }[];
}

export interface QaApplicationRef {
  id: string;
  code: string;
  name: string;
  project_id: string;
}

export interface QaRun {
  id: string;
  application: QaApplicationRef;
  app_version_id: string;
  version: number;
  task_id: string | null;
  status: QaRunStatus;
  triggered_by: "agent" | "user";
  requested_by: { id: string; username: string } | null;
  /** queued 時各數字為 0、`by_type` 為 `{}` */
  summary: QaSummary;
  /** 例如 QA_ENVIRONMENT_UNAVAILABLE */
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
  /** 進行中而且目前使用者可以觸發 */
  can_cancel: boolean;
  /** 目前使用者可以觸發（重新執行 QA） */
  can_run: boolean;
}

export interface QaTestCaseRef {
  id: string;
  type: QaCaseType;
  source: "platform" | "agent";
  title: string;
  fingerprint: string;
}

export interface QaResult {
  id: string;
  test_case: QaTestCaseRef;
  status: QaResultStatus;
  duration_ms: number | null;
  message: string | null;
  /** 已截斷、遮罩 */
  log_excerpt: string | null;
  created_at: string;
}

export interface QaRunDetail extends QaRun {
  results: QaResult[];
}

/** 完整日誌的結尾；太長時 `truncated`。 */
export interface QaRunLog {
  qa_run_id: string;
  available: boolean;
  content: string;
  size: number;
  truncated: boolean;
}

export interface QaTestCase {
  id: string;
  app_version_id: string;
  type: QaCaseType;
  source: "platform" | "agent";
  title: string;
  steps: unknown[];
  expected: Record<string, unknown>;
  fingerprint: string;
  created_at: string;
}

/** 最近 30 天已完成（passed／failed）的執行；`rate` 為 0～1，沒有資料為 null。 */
export interface QaPassRate {
  application: QaApplicationRef;
  total: number;
  passed: number;
  rate: number | null;
}

/** POST /applications/{id}/qa/runs 的 body；省略 `version_id` 代表目前測試版本。 */
export interface CreateQaRunRequest {
  version_id?: string;
}

export interface ListQaRunsParams {
  applicationId?: string;
  status?: QaRunStatus;
  page?: number;
  pageSize?: number;
}

// ---- SSE 事件 payload（工作區專案事件頻道） ----

/** `qa.started` */
export interface QaStartedPayload {
  qa_run_id: string;
  application_id: string;
  app_version_id: string;
  version: number;
  status: "running";
  task_id: string | null;
}

/** `qa.case.completed`（批次）：已完成案例數與這一批的結果。 */
export interface QaCaseCompletedPayload {
  qa_run_id: string;
  completed: number;
  total: number;
  results: { test_case_id: string; title: string; type: QaCaseType; status: QaResultStatus }[];
}

/** `qa.completed` */
export interface QaCompletedPayload {
  qa_run_id: string;
  application_id: string;
  app_version_id: string;
  version: number;
  status: QaRunStatus;
  summary: QaSummary;
  error_code: string | null;
}

/** 任務樹 `testing` 子任務的 `result`（成功或失敗都有）。 */
export interface QaTaskResult {
  qa_run_id: string;
  qa_status: "passed" | "failed" | "error";
  qa_summary: QaSummary;
  /** `/applications/{application_id}?tab=tests&run={qa_run_id}` */
  qa_url: string;
  app_version_id: string;
  version: number;
}
