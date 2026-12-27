/**
 * 發布申請與兩段核准（P5-e2，#77）。後端對應：apps/api/app/schemas/application.py 的 Release* 型別。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 */

import type { DeploymentSummary } from "./applications";
import type { UserRef } from "./projects";

/** 變更類型：只改 DSL、程式碼服務、破壞性變更（決定需要誰核准）。 */
export type ChangeClass = "dsl_only" | "code" | "destructive";

export type ReleaseStatus =
  | "pending"
  | "owner_approved"
  | "approved"
  | "deploying"
  | "deployed"
  | "failed"
  | "rejected"
  | "cancelled"
  | "rolled_back";

/** 核准階段：Project owner、IT Admin。 */
export type ReleaseStage = "owner" | "it_admin";

/** 申請發布前的一項檢查（key：project_active、not_in_production、test_version、scan、qa、service_migrations、secrets）。 */
export interface GateItem {
  key: string;
  label: string;
  passed: boolean;
  message: string;
  code: string | null;
  fields: string[];
}

export interface SchemaBlockedItem {
  entity: string;
  field: string | null;
  code: string;
  message: string;
  suggestion: string;
}

export interface SchemaRetainedItem {
  entity: string;
  field: string | null;
  message: string;
}

/** 資料結構（schema）的預覽：dry-run 的結果。 */
export interface SchemaCheck {
  status: "applied" | "noop" | "planned" | "rejected";
  is_rollback: boolean;
  operations: number;
  blocked: SchemaBlockedItem[];
  retained: SchemaRetainedItem[];
}

export interface ServiceChange {
  name: string;
  status: "added" | "removed" | "changed" | "unchanged";
  from_image_digest: string | null;
  to_image_digest: string | null;
}

export interface VersionRef {
  id: string;
  version: number;
}

/** `GET /applications/{id}/releases/preview?version_id=` */
export interface ReleasePreview {
  application_id: string;
  version: VersionRef;
  /** 目前正式版本；null＝第一次發布。 */
  base_version: VersionRef | null;
  /** 被擋下時為 null。 */
  change_class: ChangeClass | null;
  required_stages: ReleaseStage[];
  /** 申請人是 Project owner 時，owner 階段自動通過。 */
  owner_auto_approved: boolean;
  gates: GateItem[];
  gates_passed: boolean;
  /** runtime 不能用時為 null。 */
  schema_check: SchemaCheck | null;
  schema_blocked: boolean;
  services: ServiceChange[];
  in_progress_release_id: string | null;
  can_request: boolean;
}

export interface ReleaseApplicationRef {
  id: string;
  code: string;
  name: string;
  project_id: string;
}

export interface ReleaseApproval {
  id: string;
  stage: ReleaseStage;
  approver: UserRef | null;
  decision: "approved" | "rejected";
  comment: string | null;
  auto: boolean;
  created_at: string;
}

/** 申請列表的一筆。 */
export interface Release {
  id: string;
  application: ReleaseApplicationRef;
  version: VersionRef;
  base_version: VersionRef | null;
  change_class: ChangeClass;
  status: ReleaseStatus;
  current_stage: ReleaseStage | null;
  required_stages: ReleaseStage[];
  requested_by: UserRef | null;
  note: string | null;
  scan_status: string;
  qa_status: string;
  deployment_id: string | null;
  decided_at: string | null;
  error_code: string | null;
  error_message: string | null;
  can_approve: boolean;
  can_cancel: boolean;
  created_at: string;
  updated_at: string;
}

/** 申請當下的閘門快照（後端存成 JSON，欄位都可能缺）。 */
export interface ReleaseGateSnapshot {
  checked_at?: string;
  gates?: GateItem[];
  scan_status?: string;
  qa_status?: string;
  require_qa_passed?: boolean;
  test_deployment?: unknown;
  schema_check?: SchemaCheck | null;
  services?: ServiceChange[];
  [key: string]: unknown;
}

export interface ReleaseCompareRef {
  from_version_id: string;
  to_version_id: string;
  api_path: string;
}

/** `GET /releases/{id}`、申請／核准／退回／取消的回應。 */
export interface ReleaseDetail extends Release {
  approvals: ReleaseApproval[];
  gate_snapshot: ReleaseGateSnapshot;
  compare: ReleaseCompareRef | null;
  deployment: DeploymentSummary | null;
}

/** `POST /applications/{id}/releases` 的請求。 */
export interface CreateReleaseRequest {
  version_id: string;
  note?: string;
}

export interface ReleaseDecisionRequest {
  comment?: string;
}

export interface ListReleasesParams {
  status?: ReleaseStatus;
  applicationId?: string;
  awaitingMe?: boolean;
  page?: number;
  pageSize?: number;
}

/** `GET /applications/{id}/environments/production/rollback-preview?to=` */
export interface RollbackPreview {
  application_id: string;
  from_version: VersionRef;
  to_version: VersionRef;
  schema_check: SchemaCheck;
  blocked: boolean;
  services: ServiceChange[];
}

/** `POST /applications/{id}/environments/production/rollback` 的請求（回 202 部署資料）。 */
export interface ProductionRollbackRequest {
  to_version_id: string;
  reason: string;
}
