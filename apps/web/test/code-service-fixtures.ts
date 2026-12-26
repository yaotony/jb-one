import type { Application, Build, BuildCheck, BuildSummary, CodeService } from "@jb-one/shared-types";

export function makeSummary(overrides: Partial<BuildSummary> = {}): BuildSummary {
  return {
    id: "b-1",
    service_id: "s-1",
    trigger: "agent",
    git_branch: "main",
    git_commit: "abcdef1234567890",
    pr_number: null,
    status: "passed",
    attempt: 1,
    image_digest: "sha256:deadbeef",
    duration_ms: 12_500,
    error_code: null,
    error_message: null,
    failed_checks: [],
    task_id: null,
    retry_of: null,
    triggered_by: null,
    created_at: "2026-12-24T03:04:05Z",
    started_at: "2026-12-24T03:04:06Z",
    finished_at: "2026-12-24T03:04:18Z",
    ...overrides,
  };
}

export function makeCheck(overrides: Partial<BuildCheck> = {}): BuildCheck {
  return {
    name: "ruff",
    label: "Ruff 檢查",
    status: "passed",
    summary: "沒有問題",
    details: [],
    duration_ms: 800,
    ...overrides,
  };
}

export function makeBuild(overrides: Partial<Build> = {}): Build {
  return {
    ...makeSummary(),
    service_name: "leave_api",
    application_id: "a-1",
    checks: [makeCheck()],
    has_log: true,
    can_manage: true,
    ...overrides,
  };
}

export function makeService(overrides: Partial<CodeService> = {}): CodeService {
  return {
    id: "s-1",
    application_id: "a-1",
    name: "leave_api",
    kind: "api",
    purpose: "請假申請 API",
    status: "active",
    current_build: makeSummary(),
    can_manage: true,
    created_at: "2026-12-20T03:00:00Z",
    updated_at: "2026-12-24T03:00:00Z",
    ...overrides,
  };
}

export function makeApplication(overrides: Partial<Application> = {}): Application {
  return {
    id: "a-1",
    project_id: "p-1",
    code: "leave",
    name: "請假系統",
    status: "draft",
    owner: { id: "u-1", employee_no: "E001", username: "alice" },
    department: { id: "d-1", code: "hr", name: "人資部" },
    test_version_id: null,
    current_version_id: null,
    gitea_repo: "jb/leave",
    repo: {
      status: "ready",
      attempts: 1,
      last_error_code: null,
      last_error: null,
      last_attempt_at: null,
      provisioned_at: null,
    },
    can_manage: true,
    created_at: "2026-12-20T03:00:00Z",
    updated_at: "2026-12-20T03:00:00Z",
    ...overrides,
  } as Application;
}
