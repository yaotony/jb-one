/**
 * 應用執行服務（apps/runtime，#82）的 manifest 型別。
 * 後端對應：`GET /runtime/apps/{code}/manifest?env=test`（jb_one_runtime/manifest.py）。
 * 錯誤碼：401 `UNAUTHORIZED`、403 `APP_ACCESS_DENIED`、404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED`。
 */

import type { Page, Report, ReportAggregate, ReportChartType, ReportPeriod, ReportRange } from "./application-dsl";

export interface RuntimeRoleRef {
  code: string;
  name: string;
}

export interface RuntimeMenuPage {
  type: "page";
  name: string;
  /** 指到 `pages[].code`。 */
  page: string;
}

export interface RuntimeMenuServicePage {
  type: "service_page";
  name: string;
  service: string;
  page: string;
}

export type RuntimeMenuLink = RuntimeMenuPage | RuntimeMenuServicePage;

export interface RuntimeMenuGroup {
  type: "group";
  name: string;
  children: RuntimeMenuLink[];
}

/** 選單項目：群組、頁面、服務頁面（判別欄位 `type`）。 */
export type RuntimeMenuItem = RuntimeMenuGroup | RuntimeMenuPage | RuntimeMenuServicePage;

export type RuntimeEntityAction = "create" | "read" | "update" | "delete";

/** 資料列範圍；使用者在該實體沒有任何權限時為 null。 */
export type RuntimeEntityScope = "own" | "department" | "department_tree" | "all" | null;

export interface RuntimeSystemField {
  code: string;
  type: string;
}

export interface RuntimeTransition {
  code: string;
  name: string;
  from: string[];
  to: string;
}

export interface RuntimeEntity {
  code: string;
  name: string;
  title_field: string | null;
  soft_delete: boolean;
  /** DSL 原樣的欄位定義。 */
  fields: Record<string, unknown>[];
  system_fields: RuntimeSystemField[];
  actions: RuntimeEntityAction[];
  scope: RuntimeEntityScope;
  /** DSL 原樣；沒有簽核流程為 []。 */
  states: Record<string, unknown>[];
  transitions: RuntimeTransition[];
  /** 簽核流程的初始狀態；沒有簽核流程為 null。 */
  initial_state: string | null;
}

/** 應用執行環境：測試（/runtime/test）與正式（/runtime/prod）。 */
export type RuntimeEnv = "test" | "production";

export interface RuntimeManifest {
  app: { code: string; name: string; description: string | null };
  environment: RuntimeEnv;
  version: { id: string; version: number; dsl_version: string };
  user: {
    id: string;
    /** 顯示名稱（= username）。 */
    name: string;
    department: { id: string; name: string } | null;
    roles: RuntimeRoleRef[];
  };
  menu: RuntimeMenuItem[];
  /** DSL 原樣的頁面物件，只含使用者看得到的。 */
  pages: Page[];
  entities: RuntimeEntity[];
  /** 只含看得到的 dashboard 頁引用到的 dashboard，DSL 原樣。 */
  dashboards: Record<string, unknown>[];
  /** 使用者能看的報表（P6-e；報表的 `roles` 與使用者角色有交集或沒寫），DSL 原樣。舊版 runtime 沒有這個鍵。 */
  reports?: Report[];
}

// ---- 資料列 CRUD、名錄（#83） ----
// 後端對應：jb_one_runtime/api/records.py、api/directory.py。

/** 記錄裡單一欄位的 JSON 值：decimal 是字串、integer 是數字、日期與時間是 ISO 字串、沒有值是 null。 */
export type RuntimeRecordValue = string | number | boolean | null;

export interface RuntimeRecord {
  id: string;
  /** DSL 宣告的全部自訂欄位，加上 state、created_by、created_department_id、created_at、updated_at。 */
  values: Record<string, RuntimeRecordValue>;
  /** user、department、reference 欄位與 created_by、created_department_id 的顯示名稱；無法檢視時為 null。 */
  display: Record<string, string | null>;
  /** 這位使用者對這筆記錄能做的動作。 */
  actions: RuntimeEntityAction[];
}

/** 列表回應的 `meta`。 */
export interface RuntimeListMeta {
  page: number;
  page_size: number;
  total: number;
}

export interface RuntimeHistoryChange {
  field: string;
  from: RuntimeRecordValue;
  to: RuntimeRecordValue;
  /** user、department、reference 欄位的名稱；其他型別或無法檢視為 null。 */
  from_display: string | null;
  to_display: string | null;
}

/** 異動紀錄的動作：CRUD 與簽核引擎（#84）；舊資料可能有其他字串。 */
export type RuntimeHistoryAction =
  | "create"
  | "update"
  | "delete"
  | "transition"
  | "submit"
  | "approve"
  | "reject"
  | (string & {});

export interface RuntimeCodeName {
  code: string;
  name: string;
}

export interface RuntimeHistoryEntry {
  id: number;
  action: RuntimeHistoryAction;
  actor: { id: string; name: string } | null;
  from_state: string | null;
  to_state: string | null;
  changes: RuntimeHistoryChange[];
  comment: string | null;
  /** `transition`／`submit`／`approve`／`reject` 才有值，其他為 null（#84）。 */
  transition: RuntimeCodeName | null;
  /** `approve`／`reject` 才有值：是哪一關（#84）。 */
  step: RuntimeCodeName | null;
  created_at: string;
}

/** `DELETE` 的回應；硬刪除時 `deleted_at` 為 null。 */
export interface RuntimeDeleteResult {
  id: string;
  deleted_at: string | null;
}

export interface RuntimeDirectoryUser {
  id: string;
  name: string;
  employee_no: string;
  department: { id: string; name: string } | null;
}

export interface RuntimeDirectoryDepartment {
  id: string;
  name: string;
  parent_id: string | null;
  depth: number;
}

/** 422 `VALIDATION_ERROR` 的 `error.details` 項目。 */
export interface RuntimeFieldError {
  field: string;
  code: string;
  message: string;
}

export interface RuntimeListFilterRange {
  gte?: string;
  lte?: string;
  contains?: string;
}

/** 列表查詢參數：`filters` 的陣列是 `filter[f]=v`（可重複），物件是 `filter[f][gte|lte|contains]`。 */
export interface RuntimeListQuery {
  list_page?: string;
  q?: string;
  sort?: string;
  page?: number;
  page_size?: number;
  filters?: Record<string, string[] | RuntimeListFilterRange>;
}

// ---- 簽核引擎、我的待簽、應用 Dashboard（#84） ----
// 後端對應：jb_one_runtime/api/approvals.py、approvals/、dashboards.py；平台 api `GET /api/v1/me/inbox`。
// 錯誤碼：409 `INVALID_TRANSITION`／`APPROVER_INACTIVE`、422 `VALIDATION_ERROR`／`APPROVER_UNRESOLVED`。

/** `POST .../records/{id}/transitions/{transition}` 的 body（可以整個省略）。 */
export interface RuntimeTransitionRequest {
  comment?: string | null;
  /** 只能是 transition 的 `fields`；值的格式同 `RuntimeRecord.values`。 */
  values?: Record<string, RuntimeRecordValue>;
}

/** `POST .../records/{id}/approval/{approve|reject}` 的 body；退回必填 `comment`。 */
export interface RuntimeApprovalDecisionRequest {
  comment?: string | null;
}

export type RuntimeApprovalDecision = "approve" | "reject";

export interface RuntimeStateRef {
  code: string;
  name: string;
  editable: boolean;
  final: boolean;
}

/** 我現在可以執行的 transition（前端只顯示這些按鈕）。 */
export interface RuntimeAvailableTransition {
  code: string;
  name: string;
  to: RuntimeStateRef;
  require_comment: boolean;
  /** 執行後會進入簽核。 */
  has_approval: boolean;
  /** 對話框要填的欄位（DSL 順序）。 */
  fields: { field: string; name: string; required: boolean }[];
}

export type RuntimeApprovalInstanceStatus = "in_progress" | "approved" | "rejected";
export type RuntimeApprovalStepStatus =
  | "waiting"
  | "pending"
  | "approved"
  | "rejected"
  | "skipped"
  | "cancelled";

export interface RuntimeApprovalUser {
  id: string;
  name: string;
  /** false：核准人已停用（顯示「已停用」）。 */
  active: boolean;
}

export interface RuntimeApprovalApprover {
  user: RuntimeApprovalUser;
  status: RuntimeApprovalStepStatus;
  comment: string | null;
  acted_at: string | null;
}

export interface RuntimeApprovalGroup {
  /** DSL `approvers[]` 的索引。 */
  index: number;
  type: "role" | "department_manager" | "record_user_field" | "user" | (string & {});
  status: RuntimeApprovalStepStatus;
  approvers: RuntimeApprovalApprover[];
}

export interface RuntimeApprovalStep {
  code: string;
  name: string;
  state: string | null;
  /** DSL `steps[]` 的索引。 */
  seq: number;
  mode: "all" | "any";
  status: RuntimeApprovalStepStatus;
  /** 送出時條件不成立而跳過：`"condition"`（`groups` 是空的）。 */
  skipped_reason: "condition" | null;
  activated_at: string | null;
  groups: RuntimeApprovalGroup[];
}

export interface RuntimeApprovalInstance {
  id: string;
  transition: RuntimeCodeName;
  status: RuntimeApprovalInstanceStatus;
  from_state: RuntimeStateRef | null;
  target_state: RuntimeStateRef | null;
  reject_to: RuntimeStateRef | null;
  requested_by: RuntimeApprovalUser;
  created_at: string;
  completed_at: string | null;
  /** 只有 `in_progress` 時有值：目前這一關的代碼。 */
  current_step: string | null;
  steps: RuntimeApprovalStep[];
}

/** `GET .../records/{id}/approvals`：明細頁的狀態、可用動作與簽核鏈。 */
export interface RuntimeApprovalView {
  record_id: string;
  entity: string;
  /** 沒有簽核流程的實體為 null。 */
  state: RuntimeStateRef | null;
  transitions: RuntimeAvailableTransition[];
  /** 我是目前這一關還沒簽的核准人時是 `["approve", "reject"]`。 */
  approval_actions: RuntimeApprovalDecision[];
  current_instance_id: string | null;
  /** 新到舊，含已退回的。 */
  instances: RuntimeApprovalInstance[];
}

/** 執行 transition、核准、退回的回應。`record.actions` 是呼叫者的動作。 */
export interface RuntimeTransitionResult {
  record: RuntimeRecord;
  approvals: RuntimeApprovalView;
}

/** 等我處理的一筆簽核（`GET /runtime/apps/{code}/inbox`；`me/inbox` 多一個 `app`）。 */
export interface RuntimeInboxItem {
  app?: RuntimeCodeName;
  instance_id: string;
  entity: RuntimeCodeName;
  /** 該實體在 DSL 裡第一個 `type: "detail"` 頁的代碼（開明細頁用）；沒有 detail 頁為 null。 */
  detail_page: string | null;
  record_id: string;
  title: string | null;
  state: RuntimeCodeName | null;
  transition: RuntimeCodeName;
  step: RuntimeCodeName;
  requested_by: { id: string; name: string };
  requested_department: { id: string; name: string | null } | null;
  submitted_at: string;
  pending_since: string;
}

export interface MeInboxApp {
  code: string;
  name: string;
  /** false：我在這個應用沒有角色、只是被指派簽核。 */
  has_access: boolean;
  roles: RuntimeRoleRef[];
  pending_count: number;
}

/** `GET /api/v1/me/inbox`。 */
export interface MeInbox {
  /** 這份待簽來自哪個環境（沒指定時由後端挑：有已發布的應用就是 production）。 */
  environment: RuntimeEnv;
  /** 全部待簽數（不受 limit 影響）。 */
  pending_total: number;
  my_apps_count: number;
  apps: MeInboxApp[];
  /** 舊到新，最多 limit 筆；每筆都有 `app`。 */
  items: (RuntimeInboxItem & { app: RuntimeCodeName })[];
  unavailable_apps: string[];
}

export interface RuntimeDashboardGroup {
  /** enum／state 是代碼、boolean 是 true／false、user／department／reference 是 id；沒有值的群是 null。 */
  key: string | boolean | null;
  /** 顯示名稱；user／department／reference 查不到或無權檢視時為 null，沒有值的群是「（未填）」。 */
  label: string | null;
  /** count 與 integer 加總是數字，decimal 加總是字串。 */
  value: number | string;
}

interface RuntimeDashboardWidgetBase {
  code: string;
  title: string;
  entity: string;
}

export interface RuntimeCountWidgetResult extends RuntimeDashboardWidgetBase {
  type: "count";
  value: number;
}

export interface RuntimeSumWidgetResult extends RuntimeDashboardWidgetBase {
  type: "sum";
  field: string;
  /** integer 欄位是數字，decimal 欄位是字串。 */
  value: number | string;
}

export interface RuntimeGroupByWidgetResult extends RuntimeDashboardWidgetBase {
  type: "group_by";
  group_by: string;
  aggregate: "count" | "sum";
  field: string | null;
  groups: RuntimeDashboardGroup[];
}

/** 報表 widget（P6-e）：只回引用，資料由前端呼叫 `GET …/reports/{report}`。 */
export interface RuntimeReportWidgetResult {
  code: string;
  title: string;
  type: "report";
  report: string;
}

export type RuntimeWidgetResult =
  | RuntimeCountWidgetResult
  | RuntimeSumWidgetResult
  | RuntimeGroupByWidgetResult
  | RuntimeReportWidgetResult;

/** `GET /runtime/apps/{code}/dashboards/{dashboard}`。 */
export interface RuntimeDashboardData {
  code: string;
  name: string;
  generated_at: string;
  widgets: RuntimeWidgetResult[];
}

// ---- 報表（P6-e #66） ----
// 後端對應：jb_one_runtime/api/reports.py、reports/（query、params、export）。
// 錯誤碼：403 `FORBIDDEN`（報表的 roles 或實體沒有 read）、404、422 `VALIDATION_ERROR`（參數）、
// 413 `REPORT_TOO_LARGE`（匯出檔太大）、504 `REPORT_TIMEOUT`（查詢逾時）。

/** 日期區間關鍵字（Asia/Taipei 日曆）；`all`＝不限日期（覆蓋 DSL 的 default_range）。 */
export type RuntimeReportRange = ReportRange | "all";

/** `GET …/reports/{report}` 的 query（全部選填）。`range` 不能和 `from`／`to` 一起給。 */
export interface RuntimeReportQuery {
  /** `YYYY-MM-DD`，含頭含尾。 */
  from?: string;
  to?: string;
  range?: RuntimeReportRange;
  department_id?: string;
  page?: number;
  /** 1～1000，預設 100。 */
  page_size?: number;
}

export type RuntimeReportExportFormat = "xlsx" | "pdf";

export interface RuntimeReportColumn {
  /** 分組／明細是欄位代碼，統計值是 measure 代碼。 */
  key: string;
  label: string;
  kind: "group" | "measure" | "field";
  /** 欄位邏輯型別；日期分組是 `date`，count 是 `integer`，avg 是 `decimal`。 */
  type: string;
  aggregate?: ReportAggregate;
  /** 統計值引用的欄位（count 是 null）。 */
  field?: string | null;
  period?: ReportPeriod;
  /** decimal 的小數位數。 */
  scale?: number;
}

/** 一格：`value` 是和 Record 相同格式的 JSON 值；`label` 是顯示文字（enum／state／boolean／user／department／reference／日期分組），其他型別是 null。 */
export interface RuntimeReportCell {
  value: string | number | boolean | null;
  label: string | null;
}

export interface RuntimeReportData {
  code: string;
  name: string;
  description: string | null;
  entity: RuntimeCodeName;
  /** aggregate：統計（group_by＋measures）；detail：明細（columns）。 */
  kind: "aggregate" | "detail";
  chart: {
    type: ReportChartType;
    /** 圖表用的 measure 代碼（明細報表是 null）。 */
    measure: string | null;
    /** 類別軸＝第一個分組欄位。 */
    category: string | null;
    /** 第二個分組欄位（bar／line 的系列）。 */
    series: string | null;
  };
  parameters: {
    date_field: string | null;
    department_field: string | null;
    default_range: ReportRange | null;
    /** 實際套用的區間（已換算 range／default_range），沒有就是 null。 */
    from: string | null;
    to: string | null;
    range: RuntimeReportRange | null;
    department: { id: string; name: string | null } | null;
  };
  columns: RuntimeReportColumn[];
  rows: RuntimeReportCell[][];
  generated_at: string;
}

export interface RuntimeReportMeta {
  /** 筆數（已套用 max_rows 上限）。 */
  total: number;
  /** 資料超過 max_rows，超過的列不回傳。 */
  truncated: boolean;
  max_rows: number;
  page: number;
  page_size: number;
}
