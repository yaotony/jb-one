/**
 * 程式碼服務、建置、檢查結果的型別（P4-c #51）。
 * 後端對應：apps/api/app/schemas/code_service.py
 * （`/api/v1/applications/{id}/services`、`/api/v1/services/{id}`、`/api/v1/services/{id}/builds`、
 * `/api/v1/builds/{id}`、`…/log`、`…/diff`、`…/retry`）。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 */

import type { UserRef } from "./projects";

/** 服務種類：api（後端服務）、page（前端頁面）。 */
export type CodeServiceKind = "api" | "page";

export type CodeServiceStatus = "active" | "archived";

/** 建置觸發來源：agent（AI 任務）、manual（手動）、merge（PR 合併）。 */
export type BuildTrigger = "agent" | "manual" | "merge";

export type BuildStatus = "queued" | "building" | "checking" | "passed" | "failed";

/** 單項品質檢查的結果。 */
/** error：平台問題（例如弱點資料庫過期），畫面視為「無法執行」。 */
export type BuildCheckStatus = "passed" | "failed" | "skipped" | "error";

export interface BuildCheck {
  /** 檢查代碼：build、secret_scan、dockerfile_user、ruff、mypy、pytest、eslint、tsc、vitest、semgrep、trivy_image、gitleaks… */
  name: string;
  /** 給人看的名稱。 */
  label: string;
  status: BuildCheckStatus;
  summary: string;
  /** 重點錯誤（已遮掉秘密）。 */
  details: string[];
  duration_ms: number;
}

export interface BuildSummary {
  id: string;
  service_id: string;
  trigger: BuildTrigger;
  git_branch: string;
  git_commit: string;
  pr_number: number | null;
  status: BuildStatus;
  /** 第幾次修正（重試＋1）。 */
  attempt: number;
  image_digest: string | null;
  duration_ms: number | null;
  error_code: string | null;
  error_message: string | null;
  /** 未通過的檢查代碼。 */
  failed_checks: string[];
  /** 觸發這次建置的 AI 任務（手動建置為 null）。 */
  task_id: string | null;
  retry_of: string | null;
  triggered_by: UserRef | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface Build extends BuildSummary {
  service_name: string;
  application_id: string;
  checks: BuildCheck[];
  has_log: boolean;
  /** 能否重試（Project owner 或 applications.manage）。 */
  can_manage: boolean;
}

export interface CodeService {
  id: string;
  application_id: string;
  /** 服務名稱，同應用 repo 的子目錄。 */
  name: string;
  kind: CodeServiceKind;
  purpose: string | null;
  status: CodeServiceStatus;
  /** 最近一次觸發的建置。 */
  current_build: BuildSummary | null;
  /** 能否觸發建置（Project owner 或 applications.manage）。 */
  can_manage: boolean;
  created_at: string;
  updated_at: string;
}

/** POST /api/v1/services/{id}/builds 的請求；分支 1～200 字元。 */
export interface TriggerBuildRequest {
  branch: string;
}

/** GET /api/v1/builds/{id}/log 的 data。 */
export interface BuildLog {
  build_id: string;
  /** 日誌檔是否存在（還沒開始建置時為 false）。 */
  available: boolean;
  /** 日誌內容（已遮掉秘密）；太長時只回結尾。 */
  content: string;
  size: number;
  truncated: boolean;
}

/** GET /api/v1/builds/{id}/diff 的 data。 */
export interface BuildDiff {
  build_id: string;
  /** pull_request：PR 的 diff；branch：分支與 main 目前內容的差異。 */
  source: "pull_request" | "branch";
  pr_number: number | null;
  base: string;
  /** 分支名稱（PR）或 commit sha（branch）。 */
  head: string;
  files_changed: number;
  /** unified diff。 */
  diff: string;
  truncated: boolean;
}

/** POST /api/v1/services/{id}/pull-requests/{number}/comments 的請求；1～4000 字。 */
export interface PullRequestCommentRequest {
  body: string;
}

/** 對 AI 開的 PR 留意見的結果（202）：意見已交給程式碼階段 Agent 重跑。 */
export interface PullRequestCommentResult {
  service_id: string;
  pr_number: number;
  task_id: string;
  stage: string;
  revision_id: string;
  gitea_comment_id: number | null;
  task_status: string;
}
