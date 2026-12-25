/**
 * Application、版本、部署、應用 repo 的型別（P4-a #47；欄位依 Phase 3 #44）。
 * 後端對應：apps/api/app/schemas/application.py（`/api/v1/projects/{id}/application`、
 * `/api/v1/applications/{id}`、`…/versions`、`…/deployments`、`…/repo/provision`）。
 *
 * Agent token 不在任何回應裡；`repo` 只有建立狀態。
 */

import type { DepartmentRef, UserRef } from "./projects";

/** 應用狀態：draft（還沒有測試版本）、testing（測試環境有版本）。 */
export type ApplicationStatus = "draft" | "testing";

/** 版本狀態；rejected 是驗證或 dry-run 失敗、保留給人看的版本。 */
export type AppVersionStatus = "validated" | "deployed" | "superseded" | "rejected";

/** 部署環境；正式環境（production）Phase 5 才加。 */
export type DeploymentEnvironment = "test";

export type DeploymentStatus = "queued" | "running" | "succeeded" | "failed";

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
  /** 正式環境版本（Phase 5 才有）。 */
  current_version_id: string | null;
  /** Gitea 上的應用 repo（`owner/name`）；repo、分支保護、Agent token 都完成才有值。 */
  gitea_repo: string | null;
  repo: RepoProvision;
  /** 能否管理（重建應用 repo 等）：Project owner 或有 applications.manage。 */
  can_manage: boolean;
  created_at: string;
  updated_at: string;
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
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

/** `GET /applications/{id}/versions`、`/deployments` 的 `meta`。 */
export interface ApplicationListMeta {
  page: number;
  page_size: number;
  total: number;
}
