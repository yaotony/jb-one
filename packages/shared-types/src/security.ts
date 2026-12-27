/**
 * Security Scan 閘門的型別（P5-c #74）。
 * 後端對應：apps/api/app/schemas/security.py
 * （`/api/v1/builds/{id}/findings`、`/api/v1/security/{findings,settings,exceptions,scans}`）。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 */

import type { BuildCheck, BuildStatus, BuildTrigger } from "./code-services";
import type { UserRef } from "./projects";

export type SecuritySeverity = "critical" | "high" | "medium" | "low" | "unknown";

export type SecurityTool = "semgrep" | "trivy_image" | "gitleaks";

/** 擋建置的門檻：這個嚴重度以上（含）的 finding 會擋下建置。 */
export type SecurityThreshold = "critical" | "high" | "medium" | "low";

export interface SecurityFinding {
  id: string;
  build_id: string;
  application_id: string;
  service_id: string;
  service_name: string;
  tool: SecurityTool;
  rule_id: string;
  severity: SecuritySeverity;
  file: string | null;
  line: number | null;
  package: string | null;
  installed_version: string | null;
  fixed_version: string | null;
  message: string;
  fingerprint: string;
  /** 命中的例外；非 null＝被例外蓋掉（不擋建置）。 */
  exception_id: string | null;
  created_at: string;
}

export interface SecuritySettings {
  severity_threshold: SecurityThreshold;
  updated_by: UserRef | null;
  updated_at: string;
  /** 目前使用者能否修改（有 `security.manage`）。 */
  can_manage: boolean;
}

export interface UpdateSecuritySettingsRequest {
  severity_threshold: SecurityThreshold;
}

export type SecurityExceptionStatus = "active" | "expired" | "revoked";

export interface SecurityException {
  id: string;
  application_id: string;
  application_code: string;
  application_name: string;
  tool: SecurityTool;
  rule_id: string;
  package: string | null;
  reason: string;
  expires_at: string;
  created_by: UserRef | null;
  created_at: string;
  revoked_at: string | null;
  revoked_by: UserRef | null;
  status: SecurityExceptionStatus;
}

/** `POST /security/exceptions`：`expires_at` 必須在未來且不超過 90 天，理由必填，否則 422。 */
export interface CreateSecurityExceptionRequest {
  application_id: string;
  tool: SecurityTool;
  rule_id: string;
  package?: string | null;
  reason: string;
  /** ISO 8601 */
  expires_at: string;
}

/** 掃描結果：error＝平台問題（例如弱點資料庫過期），不是程式碼的錯。 */
export type SecurityScanStatus = "passed" | "failed" | "error" | "not_run";

/** `GET /security/scans`：每個程式碼服務最近一次結束的建置的掃描結果。 */
export interface SecurityScan {
  /** 應用所屬 Project；建置明細路由要用。 */
  project_id: string;
  application_id: string;
  application_code: string;
  application_name: string;
  service_id: string;
  service_name: string;
  build_id: string;
  trigger: BuildTrigger;
  build_status: BuildStatus;
  finished_at: string | null;
  /** 這次建置裡的三項掃描（沒跑過的不會出現）。 */
  checks: BuildCheck[];
  scan_status: SecurityScanStatus;
  /** 未被例外蓋掉的 finding 數。 */
  finding_counts: Record<SecuritySeverity, number>;
  excepted_count: number;
}

export interface ListSecurityFindingsParams {
  applicationId?: string;
  severity?: SecuritySeverity;
  tool?: SecurityTool;
  page?: number;
  pageSize?: number;
}

/** 安全掃描相關的錯誤代碼。 */
export const SecurityErrorCode = {
  /** 建置被安全掃描閘門擋下。 */
  SECURITY_GATE_BLOCKED: "SECURITY_GATE_BLOCKED",
  /** 弱點資料庫過期，無法掃描（平台問題）。 */
  SECURITY_DB_STALE: "SECURITY_DB_STALE",
  /** 平台邏輯 Agent 不能調整模型相關設定（409）。 */
  AGENT_PLATFORM_LOGIC: "AGENT_PLATFORM_LOGIC",
} as const;

export type SecurityErrorCode = (typeof SecurityErrorCode)[keyof typeof SecurityErrorCode];
