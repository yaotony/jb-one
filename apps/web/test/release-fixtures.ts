import type {
  GateItem,
  NotificationItem,
  Release,
  ReleaseDetail,
  ReleasePreview,
  RollbackPreview,
  SchemaCheck,
} from "@jb-one/shared-types";

import { makeDeployment } from "./application-fixtures";

const ALICE = { id: "u-1", employee_no: "E001", username: "alice" };

export const gate = (over: Partial<GateItem> = {}): GateItem => ({
  key: "scan",
  label: "安全掃描",
  passed: true,
  message: "掃描通過",
  code: null,
  fields: [],
  ...over,
});

export const schemaCheck = (over: Partial<SchemaCheck> = {}): SchemaCheck => ({
  status: "noop",
  is_rollback: false,
  operations: 0,
  blocked: [],
  retained: [],
  ...over,
});

export function makePreview(over: Partial<ReleasePreview> = {}): ReleasePreview {
  return {
    application_id: "a-1",
    version: { id: "v-2", version: 2 },
    base_version: { id: "v-1", version: 1 },
    change_class: "code",
    required_stages: ["owner", "it_admin"],
    owner_auto_approved: false,
    gates: [gate(), gate({ key: "qa", label: "QA 測試", message: "QA 通過" })],
    gates_passed: true,
    schema_check: schemaCheck(),
    schema_blocked: false,
    services: [{ name: "leave_api", status: "changed", from_image_digest: `sha256:${"a".repeat(64)}`, to_image_digest: `sha256:${"b".repeat(64)}` }],
    in_progress_release_id: null,
    can_request: true,
    ...over,
  };
}

export function makeRelease(over: Partial<Release> = {}): Release {
  return {
    id: "r-1",
    application: { id: "a-1", code: "it_request", name: "IT 需求單", project_id: "p-1" },
    version: { id: "v-2", version: 2 },
    base_version: { id: "v-1", version: 1 },
    change_class: "code",
    status: "pending",
    current_stage: "owner",
    required_stages: ["owner", "it_admin"],
    requested_by: ALICE,
    note: "請假單新增欄位",
    scan_status: "passed",
    qa_status: "failed",
    deployment_id: null,
    decided_at: null,
    error_code: null,
    error_message: null,
    can_approve: true,
    can_cancel: false,
    created_at: "2026-12-26T03:00:00Z",
    updated_at: "2026-12-26T03:00:00Z",
    ...over,
  };
}

export function makeReleaseDetail(over: Partial<ReleaseDetail> = {}): ReleaseDetail {
  return {
    ...makeRelease(),
    approvals: [],
    gate_snapshot: { checked_at: "2026-12-26T03:00:00Z", gates: [gate({ key: "qa", label: "QA 測試", message: "快照：QA 通過" })] },
    compare: { from_version_id: "v-1", to_version_id: "v-2", api_path: "/api/v1/applications/a-1/versions/compare" },
    deployment: null,
    ...over,
  };
}

export function makeRollbackPreview(over: Partial<RollbackPreview> = {}): RollbackPreview {
  return {
    application_id: "a-1",
    from_version: { id: "v-3", version: 3 },
    to_version: { id: "v-1", version: 1 },
    schema_check: schemaCheck({ retained: [{ entity: "leave", field: "days", message: "新欄位保留不刪" }] }),
    blocked: false,
    services: [],
    ...over,
  };
}

export function makeNotification(over: Partial<NotificationItem> = {}): NotificationItem {
  return {
    id: "n-1",
    category: "release",
    severity: "info",
    title: "有發布申請等你核准",
    body: "IT 需求單 v2",
    resource_type: "release_request",
    resource_id: "r-1",
    link: null,
    read_at: null,
    created_at: "2026-12-26T03:00:00Z",
    ...over,
  };
}

export const prodDeployment = (over: Parameters<typeof makeDeployment>[0] = {}) =>
  makeDeployment({ environment: "production", ...over });
