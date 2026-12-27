import type { AgentTask, QaApplicationRef, QaPassRate, QaResult, QaRun, QaRunDetail, QaSummary } from "@jb-one/shared-types";

export const QA_APP: QaApplicationRef = { id: "a-1", code: "it_request", name: "IT 需求單", project_id: "p-1" };

/** 5 個 API（1 失敗）、2 個權限（全過）的摘要。 */
export function makeQaSummary(over: Partial<QaSummary> = {}): QaSummary {
  return {
    total: 7,
    passed: 6,
    failed: 1,
    error: 0,
    skipped: 0,
    by_type: {
      api: { total: 5, passed: 4, failed: 1, error: 0, skipped: 0 },
      permission: { total: 2, passed: 2, failed: 0, error: 0, skipped: 0 },
    },
    failed_cases: [{ title: "建立需求單", type: "api" }],
    ...over,
  };
}

export const EMPTY_QA_SUMMARY: QaSummary = {
  total: 0,
  passed: 0,
  failed: 0,
  error: 0,
  skipped: 0,
  by_type: {},
  failed_cases: [],
};

export function makeQaRun(over: Partial<QaRun> = {}): QaRun {
  return {
    id: "qa-1",
    application: QA_APP,
    app_version_id: "v-2",
    version: 2,
    task_id: null,
    status: "failed",
    triggered_by: "agent",
    requested_by: null,
    summary: makeQaSummary(),
    error_code: null,
    error_message: null,
    started_at: "2026-12-26T03:00:00Z",
    completed_at: "2026-12-26T03:02:00Z",
    created_at: "2026-12-26T02:59:00Z",
    updated_at: "2026-12-26T03:02:00Z",
    can_cancel: false,
    can_run: true,
    ...over,
  };
}

export function makeQaResult(over: Partial<QaResult> = {}): QaResult {
  return {
    id: "r-1",
    test_case: { id: "tc-1", type: "api", source: "agent", title: "建立需求單", fingerprint: "f1" },
    status: "failed",
    duration_ms: 120,
    message: "預期 201，實際 500",
    log_excerpt: "POST /it_request/items -> 500\nTraceback ...",
    created_at: "2026-12-26T03:01:00Z",
    ...over,
  };
}

export function makeQaDetail(over: Partial<QaRunDetail> = {}): QaRunDetail {
  return {
    ...makeQaRun(),
    results: [
      makeQaResult(),
      makeQaResult({
        id: "r-2",
        test_case: { id: "tc-2", type: "permission", source: "platform", title: "未登入不能讀取", fingerprint: "f2" },
        status: "passed",
        message: null,
        log_excerpt: null,
        duration_ms: null,
      }),
    ],
    ...over,
  };
}

export function makePassRate(over: Partial<QaPassRate> = {}): QaPassRate {
  return { application: QA_APP, total: 4, passed: 3, rate: 0.75, ...over };
}

/** 在任務樹最後加上會實際執行的 testing 階段（P5-b1）。 */
export function withTesting(task: AgentTask, patch: Partial<AgentTask> = {}): AgentTask {
  const child: AgentTask = {
    ...task.children[0]!,
    id: `${task.id}-testing`,
    agent_code: "A09",
    task_type: "testing",
    stage: "testing",
    name: "測試",
    order_index: task.children.length,
    implemented: true,
    status: "queued",
    error: null,
    result: null,
    usage: { input_tokens: 0, output_tokens: 0, cost_twd: 0 },
    children: [],
    last_event_id: null,
    ...patch,
  };
  return { ...task, children: [...task.children, child] };
}
