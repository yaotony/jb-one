import type {
  AppRoleAssignmentsData,
  AppVersionDetail,
  AppVersionSummary,
  Application,
  DeploymentSummary,
} from "@jb-one/shared-types";

export function makeApplication(over: Partial<Application> = {}): Application {
  return {
    id: "a-1",
    project_id: "p-1",
    code: "it_request",
    name: "IT 需求單",
    status: "testing",
    owner: { id: "u-1", employee_no: "E001", username: "alice" },
    department: { id: "d-1", code: "it", name: "資訊部" },
    test_version_id: "v-2",
    test_version: 2,
    latest_version: 3,
    test_environment_status: "succeeded",
    current_version_id: null,
    current_version: null,
    published_at: null,
    production_environment_status: null,
    production_deployed_at: null,
    environments: {
      test: {
        version_id: "v-2",
        version: 2,
        last_deployment: { id: "dep-1", status: "succeeded", completed_at: "2026-12-21T03:05:00Z" },
      },
      production: null,
    },
    gitea_repo: "apps/it_request",
    repo: {
      status: "ready",
      attempts: 1,
      last_error_code: null,
      last_error: null,
      last_attempt_at: "2026-12-20T03:00:00Z",
      provisioned_at: "2026-12-20T03:00:00Z",
    },
    can_manage: true,
    created_at: "2026-12-20T03:00:00Z",
    updated_at: "2026-12-21T03:00:00Z",
    ...over,
  };
}

export function makeVersion(over: Partial<AppVersionSummary> = {}): AppVersionSummary {
  return {
    id: "v-2",
    version: 2,
    dsl_version: "1.0",
    status: "deployed",
    change_summary: "新增簽核欄位",
    source_task_id: "12345678-aaaa-bbbb-cccc-1234567890ab",
    source_specification_id: null,
    created_by: { id: "u-1", employee_no: "E001", username: "alice" },
    services: {},
    git_commit_hash: null,
    scan_status: "not_run",
    qa_status: "not_run",
    change_class: null,
    latest_release: null,
    environments: [],
    created_at: "2026-12-21T03:00:00Z",
    ...over,
  };
}

export function makeVersionDetail(over: Partial<AppVersionDetail> = {}): AppVersionDetail {
  return {
    ...makeVersion(),
    application_id: "a-1",
    dsl: { dsl_version: "1.0", app: { code: "it_request" } },
    ...over,
  };
}

export function makeDeployment(over: Partial<DeploymentSummary> = {}): DeploymentSummary {
  return {
    id: "dep-1",
    app_version_id: "v-2",
    version: 2,
    environment: "test",
    status: "succeeded",
    deployed_by: { id: "u-1", employee_no: "E001", username: "alice" },
    rollback_from: null,
    triggered_by: "user",
    rollback_reason: null,
    backup_path: null,
    started_at: "2026-12-21T03:00:00Z",
    completed_at: "2026-12-21T03:05:00Z",
    created_at: "2026-12-21T03:00:00Z",
    ...over,
  };
}

export function makeRoles(over: Partial<AppRoleAssignmentsData> = {}): AppRoleAssignmentsData {
  return {
    role_source: { version_id: "v-2", version: 2, kind: "test" },
    roles: [
      { code: "applicant", name: "申請人", description: null, default: true },
      { code: "it_staff", name: "IT 人員", description: null, default: false },
    ],
    assignments: [
      {
        id: "ra-1",
        role_code: "applicant",
        role_known: true,
        target_type: "user",
        user: { id: "u-2", employee_no: "E002", username: "bob" },
        department: null,
        platform_role: null,
        include_descendants: false,
        created_at: "2026-12-21T03:00:00Z",
      },
      {
        id: "ra-2",
        role_code: "legacy_role",
        role_known: false,
        target_type: "department",
        user: null,
        department: { id: "d-1", code: "it", name: "資訊部" },
        platform_role: null,
        include_descendants: true,
        created_at: "2026-12-21T03:00:00Z",
      },
    ],
    department_options: [
      { id: "d-root", code: "hq", name: "總公司", depth: 0 },
      { id: "d-1", code: "it", name: "資訊部", depth: 1 },
    ],
    platform_role_options: [{ code: "auditor", name: "Auditor" }],
    can_manage: true,
    ...over,
  };
}
