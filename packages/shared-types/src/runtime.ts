/**
 * 應用執行服務（apps/runtime，#82）的 manifest 型別。
 * 後端對應：`GET /runtime/apps/{code}/manifest?env=test`（jb_one_runtime/manifest.py）。
 * 錯誤碼：401 `UNAUTHORIZED`、403 `APP_ACCESS_DENIED`、404 `APP_NOT_FOUND`／`APP_NOT_DEPLOYED`。
 */

import type { Page } from "./application-dsl";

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

export interface RuntimeManifest {
  app: { code: string; name: string; description: string | null };
  environment: "test";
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

export interface RuntimeHistoryEntry {
  id: number;
  /** CRUD 是 `create`／`update`／`delete`；#84 起簽核 transition 也會寫入，可能是其他字串。 */
  action: string;
  actor: { id: string; name: string } | null;
  from_state: string | null;
  to_state: string | null;
  changes: RuntimeHistoryChange[];
  comment: string | null;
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
