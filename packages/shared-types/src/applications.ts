/**
 * Application、版本、部署、應用 repo 的型別（P4-a #47；欄位依 Phase 3 #44）。
 * 後端對應：apps/api/app/schemas/application.py（`/api/v1/projects/{id}/application`、
 * `/api/v1/applications/{id}`、`…/versions`、`…/deployments`、`…/repo/provision`）。
 *
 * Agent token 不在任何回應裡；`repo` 只有建立狀態。
 */

import type { ChangeClass, ReleaseStatus } from "./releases";
import type { DepartmentRef, UserRef } from "./projects";

/** 應用狀態：draft（還沒有測試版本）、testing（測試環境有版本）、published（已發布到正式環境）。 */
export type ApplicationStatus = "draft" | "testing" | "published";

/** 版本狀態；rejected 是驗證或 dry-run 失敗、保留給人看的版本。 */
export type AppVersionStatus = "validated" | "deployed" | "superseded" | "rejected";

/** 部署環境：測試（test）與正式（production）。 */
export type DeploymentEnvironment = "test" | "production";

/** 部署的觸發來源：使用者、AI 任務、發布核准、自動回復、維運。 */
export type DeploymentTrigger = "user" | "agent" | "release" | "auto_rollback" | "maintenance";

/** waiting_secrets（P4-f #54）：版本缺少應用憑證，IT Admin 補齊後自動重新排入。 */
export type DeploymentStatus = "queued" | "running" | "succeeded" | "failed" | "waiting_secrets";

/** 應用 repo 建立狀態：pending 尚未建立、ready 已建立、failed 上次失敗（可重試）。 */
export type RepoProvisionStatus = "pending" | "ready" | "failed";

/** 應用 repo 建立失敗的原因代碼（`repo.last_error_code`）。 */
export type RepoProvisionErrorCode =
  | "GIT_NOT_CONFIGURED"
  | "GIT_UNAVAILABLE"
  | "GIT_PERMISSION_DENIED"
  | "GIT_CONFLICT"
  | "GIT_NOT_FOUND"
  | "GIT_REQUEST_REJECTED"
  | (string & {});

export interface RepoProvision {
  status: RepoProvisionStatus;
  attempts: number;
  last_error_code: RepoProvisionErrorCode | null;
  /** 上次失敗的說明（不含任何憑證），可直接顯示。 */
  last_error: string | null;
  last_attempt_at: string | null;
  provisioned_at: string | null;
}

/** 測試環境（`environments.test`）：目前測試版本與最新一筆部署（P5-f #78）。 */
export interface TestEnvironment {
  version_id: string;
  version: number;
  last_deployment: { id: string; status: DeploymentStatus; completed_at: string | null } | null;
}

/** 正式環境（`environments.production`）：目前正式版本與最新一筆部署（含回復）。 */
export interface ProductionEnvironment {
  version_id: string;
  version: number;
  /** 第一次正式部署成功的時間。 */
  published_at: string | null;
  last_deployment: {
    id: string;
    status: DeploymentStatus;
    triggered_by: DeploymentTrigger;
    completed_at: string | null;
  } | null;
}

/** 兩個環境各自沒有版本（還沒部署、還沒發布）時為 null。 */
export interface ApplicationEnvironments {
  test: TestEnvironment | null;
  production: ProductionEnvironment | null;
}

export interface Application {
  id: string;
  project_id: string;
  /** 應用代碼（`^[a-z][a-z0-9_]*$`，2～40 字），也是 Gitea repo 名稱。 */
  code: string;
  name: string;
  status: ApplicationStatus;
  owner: UserRef;
  department: DepartmentRef;
  test_version_id: string | null;
  /** 測試版本的版本號（`test_version_id` 對應）；沒有測試版本為 null。 */
  test_version: number | null;
  /** 該應用目前最大的版本號；還沒有任何版本為 null。 */
  latest_version: number | null;
  /** 測試環境最新一筆部署的狀態；沒有部署為 null。 */
  test_environment_status: DeploymentStatus | null;
  /** 正式環境版本；還沒發布為 null。 */
  current_version_id: string | null;
  /** 正式版本的版本號（`current_version_id` 對應）；還沒發布為 null。 */
  current_version: number | null;
  /** 第一次正式部署成功的時間；還沒發布為 null。 */
  published_at: string | null;
  /** 正式環境最新一筆部署的狀態；沒有正式部署為 null。 */
  production_environment_status: DeploymentStatus | null;
  /** 正式環境最後一次部署成功的完成時間；沒有為 null。 */
  production_deployed_at: string | null;
  /** 兩個環境的目前版本與最新部署（P5-f #78）；上面的平面欄位保持不變。 */
  environments: ApplicationEnvironments;
  /** Gitea 上的應用 repo（`owner/name`）；repo、分支保護、Agent token 都完成才有值。 */
  gitea_repo: string | null;
  repo: RepoProvision;
  /** 能否管理（重建應用 repo 等）：Project owner 或有 applications.manage。 */
  can_manage: boolean;
  created_at: string;
  updated_at: string;
}

/** 版本的安全掃描結果：not_applicable＝沒有程式碼服務。 */
export type AppVersionScanStatus = "not_run" | "passed" | "failed" | "not_applicable";

/** 版本的 QA 結果（版本頁與應用「測試」分頁顯示，P5-b1 #75）。 */
export type AppVersionQaStatus = "not_run" | "running" | "passed" | "failed";

/** 版本最近一筆發布申請（P5-f #78）。 */
export interface LatestRelease {
  id: string;
  status: ReleaseStatus;
  change_class: ChangeClass;
  /** 核准流程有結果的時間；進行中為 null。 */
  decided_at: string | null;
}

/** 版本列表的一筆（不含 DSL 原文）。 */
export interface AppVersionSummary {
  id: string;
  version: number;
  dsl_version: string;
  status: AppVersionStatus;
  change_summary: string | null;
  source_task_id: string | null;
  source_specification_id: string | null;
  created_by: UserRef | null;
  /** 程式碼服務名稱 → image digest。 */
  services: Record<string, string>;
  git_commit_hash: string | null;
  scan_status: AppVersionScanStatus;
  qa_status: AppVersionQaStatus;
  /** 相對於目前正式版本的變更類型（P5-e2）；還沒判定為 null。 */
  change_class: ChangeClass | null;
  /** 這個版本最近一筆發布申請；沒申請過為 null（P5-f #78）。 */
  latest_release: LatestRelease | null;
  /** 這個版本目前在哪些環境（測試版本、正式版本）；可兩者都有或空。 */
  environments: DeploymentEnvironment[];
  created_at: string;
}

/** 部署列表的一筆（不含 plan／log）。 */
export interface DeploymentSummary {
  id: string;
  app_version_id: string;
  version: number;
  environment: DeploymentEnvironment;
  status: DeploymentStatus;
  deployed_by: UserRef | null;
  /** 回復部署時，從哪個版本切回來。 */
  rollback_from: string | null;
  triggered_by: DeploymentTrigger;
  /** 回復的原因（自動回復或人工回復才有）。 */
  rollback_reason: string | null;
  /** 部署前的資料備份位置；沒有備份為 null。 */
  backup_path: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

/** 部署計畫的一個 DDL 操作（apps/runtime `DeployOperation`）。 */
export interface DeploymentOperation {
  kind:
    | "create_role"
    | "create_schema"
    | "create_fixed_table"
    | "upgrade_fixed_table"
    | "create_table"
    | "add_column"
    | "widen_column"
    | "recreate_column"
    | "create_index"
    | "drop_index"
    | (string & {});
  target: string;
  sql: string;
}

/** 擋下部署的破壞性變更（`DestructiveChange`）；資料表有資料才會擋。 */
export interface DestructiveChange {
  entity: string;
  field: string | null;
  code:
    | "entity_removed"
    | "field_removed"
    | "type_changed"
    | "length_shortened"
    | "reference_target_changed"
    | "required_added"
    | "unique_added"
    | "unique_violation"
    | "enum_option_in_use"
    | "state_in_use"
    | (string & {});
  message: string;
  suggestion: string;
}

/** 切回舊版時保留下來的實體或欄位（不算破壞性）。 */
export interface RetainedItem {
  entity: string;
  field: string | null;
  message: string;
}

/** 部署後各服務的狀態（`plan.services[name]`；環境變數與憑證值不會出現）。 */
export type DeploymentServiceState =
  | "healthy"
  | "reused"
  | "unhealthy"
  | "start_failed"
  | "not_started"
  | (string & {});

/** `plan.services` 的一筆（P4-f #54）：服務在 `code-services` 內部網路的位址與健康狀態。 */
export interface DeploymentServicePlan {
  kind: string;
  image_digest: string;
  /** 內部網路位址，瀏覽器連不到；使用者走平台代理 `/api/v1/apps/{code}/svc/{service}/`。 */
  base_url: string;
  port: number;
  health_path: string;
  status: DeploymentServiceState;
  detail: string | null;
}

/** `GET /deployments/{id}` 的 `plan`；部署在算出計畫前就失敗時可能是 `{}`，所以欄位都可缺少。 */
export interface DeploymentPlan {
  status?: "applied" | "noop" | "planned" | "rejected";
  operations?: DeploymentOperation[];
  destructive?: DestructiveChange[];
  retained?: RetainedItem[];
  is_rollback?: boolean;
  from_app_version_id?: string | null;
  /** 程式碼服務的部署結果（成功與步驟失敗時才有）。 */
  services?: Record<string, DeploymentServicePlan>;
}

export interface DeploymentLogEntry {
  at: string;
  level: "info" | "warning" | "error" | (string & {});
  event: string;
  message: string;
  fields?: Record<string, unknown> | unknown[];
  /** `event` 為 `waiting_secrets` 時：還沒設定的憑證名稱（P4-f #54） */
  missing_secrets?: string[];
}

/** `GET /deployments/{id}`：部署摘要加上計畫與紀錄。 */
export interface DeploymentDetail extends DeploymentSummary {
  application_id: string;
  plan: DeploymentPlan;
  log: DeploymentLogEntry[];
}

/** 部署管理中心（`GET /deployments`，P5-f #78）的一筆：跨應用，不含 plan／log，要看全文用 `getDeployment`。 */
export interface DeploymentListItem extends DeploymentSummary {
  application_id: string;
  application_code: string;
  application_name: string;
  /** `rollback_from` 對應的版本號。 */
  rollback_from_version: number | null;
  /** 發布申請 id（發布觸發的部署才有）。 */
  release_request_id: string | null;
}

/** `GET /deployments` 的查詢參數；`from` 含、`to` 不含，比對部署建立時間，沒帶時區視為台灣時間。 */
export interface ListDeploymentsParams {
  page?: number;
  pageSize?: number;
  applicationId?: string;
  environment?: DeploymentEnvironment;
  status?: DeploymentStatus;
  triggeredBy?: DeploymentTrigger;
  from?: string;
  to?: string;
}

/** `POST /applications/{id}/deployments` 的請求（回 202 `DeploymentSummary`）。 */
export interface CreateDeploymentRequest {
  app_version_id: string;
  environment?: DeploymentEnvironment;
}

/** `POST /applications/{id}/environments/test/rollback` 的請求（回 202 `DeploymentSummary`）。 */
export interface RollbackRequest {
  app_version_id: string;
}

/** `POST /applications/{id}/test-data/reset` 的請求；`confirm_code` 必須等於應用代碼。 */
export interface TestDataResetRequest {
  confirm_code: string;
}

export interface TestDataResetTable {
  name: string;
  rows_deleted: number;
}

export interface TestDataResetResult {
  tables: TestDataResetTable[];
  rows_deleted_total: number;
  reset_at: string;
}

/** `GET /applications/{id}/versions`、`/deployments` 的 `meta`。 */
export interface ApplicationListMeta {
  page: number;
  page_size: number;
  total: number;
}

/** `GET /applications` 的查詢參數（`mine` 為 true 才帶 `mine=true`）。 */
export interface ListApplicationsParams {
  page?: number;
  pageSize?: number;
  /** 名稱或代碼包含（不分大小寫）。 */
  q?: string;
  departmentId?: string;
  status?: ApplicationStatus;
  /** true 只列已發布到正式環境的應用，false 只列尚未發布的（P5-f #78）。 */
  published?: boolean;
  /** 只列出自己有應用角色指派的應用。 */
  mine?: boolean;
}

/** `PATCH /applications/{id}` 的請求；只送有改的欄位。 */
export interface UpdateApplicationRequest {
  name?: string;
  /** 新負責人的員工編號（找不到 422、停用 409）。 */
  owner_employee_no?: string;
}

/** `GET /app-versions/{id}`：版本摘要加上 DSL 原文。 */
export interface AppVersionDetail extends AppVersionSummary {
  application_id: string;
  dsl: Record<string, unknown>;
}

// ---- 應用角色指派（後端 schemas/application.py） ----

export type AppRoleTargetType = "user" | "department" | "platform_role";

/** DSL 裡宣告的應用角色。 */
export interface AppRoleDefinition {
  code: string;
  name: string;
  description: string | null;
  default: boolean;
}

/** 角色定義取自哪個版本：有測試版本用 test，否則用最新版本 latest。 */
export interface AppRoleSource {
  version_id: string;
  version: number;
  kind: "test" | "latest";
}

export interface PlatformRoleRef {
  code: string;
  name: string;
}

/** 可指派的部門選項（依階層深度優先，`depth` 供縮排）。 */
export interface DepartmentOption {
  id: string;
  code: string;
  name: string;
  depth: number;
}

export interface AppRoleAssignment {
  id: string;
  role_code: string;
  /** 角色是否還在目前角色來源版本的 DSL 裡；false 代表 DSL 已無此角色。 */
  role_known: boolean;
  target_type: AppRoleTargetType;
  user: UserRef | null;
  department: DepartmentRef | null;
  platform_role: PlatformRoleRef | null;
  /** 只有部門指派可能為 true：含所有下層部門。 */
  include_descendants: boolean;
  created_at: string;
}

/** `GET|PUT /applications/{id}/role-assignments` 的 data。 */
export interface AppRoleAssignmentsData {
  /** 沒有任何版本時為 null（此時 `roles` 為空，無法指派）。 */
  role_source: AppRoleSource | null;
  roles: AppRoleDefinition[];
  assignments: AppRoleAssignment[];
  /** 只有 `can_manage` 才有內容，否則為空陣列。 */
  department_options: DepartmentOption[];
  platform_role_options: PlatformRoleRef[];
  can_manage: boolean;
}

/** 整組取代時的一筆指派：對象恰好一個（user_id／employee_no 算使用者）。 */
export interface AppRoleAssignmentInput {
  role_code: string;
  user_id?: string | null;
  employee_no?: string | null;
  department_id?: string | null;
  platform_role_code?: string | null;
  include_descendants?: boolean;
}

/** `PUT /applications/{id}/role-assignments` 的請求：整組取代。 */
export interface ReplaceAppRoleAssignmentsRequest {
  assignments: AppRoleAssignmentInput[];
}

/** `422 VALIDATION_ERROR` 的 `error.details` 項目（`path` 如 `assignments[0].role_code`）。 */
export interface AppRoleAssignmentProblem {
  path: string;
  message: string;
}

/** `422 DSL_INVALID` 的 `error.details` 項目（`path` 是 DSL 的 JSON 路徑，如 `$.entities[0].type`）。 */
export interface DslIssue {
  path: string;
  code: string;
  message: string;
}

// ---- 版本比較（`GET /applications/{id}/versions/compare?from=&to=`，P4-f #54） ----

export interface VersionCompareRef {
  id: string;
  version: number;
  git_commit_hash: string | null;
  dsl_version: string;
}

export type ServiceCompareStatus = "added" | "removed" | "changed" | "unchanged";

export type FileChangeStatus = "added" | "modified" | "deleted";

export interface FileDiff {
  path: string;
  status: FileChangeStatus;
  /** unified diff；單檔太大時只有狀態（`truncated`）。 */
  diff: string | null;
  truncated: boolean;
}

export interface ServiceCompare {
  name: string;
  status: ServiceCompareStatus;
  from_image_digest: string | null;
  to_image_digest: string | null;
  files: FileDiff[];
  truncated: boolean;
}

export type DslChangeKind = "added" | "removed" | "changed";

export interface DslChange {
  /** JSON 路徑，例如 `$.entities[0].fields[2].label`。 */
  path: string;
  change: DslChangeKind;
  before: unknown;
  after: unknown;
}

export interface VersionCompareData {
  from_version: VersionCompareRef;
  to_version: VersionCompareRef;
  services: ServiceCompare[];
  dsl_changes: DslChange[];
  dsl_changes_truncated: boolean;
}

// ---- 應用憑證（`GET|PUT /applications/{id}/secrets`，P4-f #54；任何回應都只有名稱） ----

export interface AppSecretItem {
  name: string;
  /** 哪些服務的 manifest 宣告需要這個憑證。 */
  required_by: string[];
  is_set: boolean;
  updated_at: string | null;
  updated_by: UserRef | null;
}

export interface AppSecretsData {
  /** 這份憑證屬於哪個環境。 */
  environment: DeploymentEnvironment;
  items: AppSecretItem[];
  /** 需要但還沒設定的名稱。 */
  missing: string[];
  /** 有 `app_secrets.manage`（IT Admin、System Admin）才能改。 */
  can_edit: boolean;
}

/** `PUT /applications/{id}/secrets`：值為 null 表示刪除；只有列出的名稱會變動。 */
export interface UpdateAppSecretsRequest {
  secrets: Record<string, string | null>;
}
