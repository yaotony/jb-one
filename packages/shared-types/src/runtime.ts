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
}

export interface RuntimeManifest {
  app: { code: string; name: string; description: string | null };
  environment: "test";
  version: { id: string; version: number; dsl_version: string };
  user: { id: string; roles: RuntimeRoleRef[] };
  menu: RuntimeMenuItem[];
  /** DSL 原樣的頁面物件，只含使用者看得到的。 */
  pages: Page[];
  entities: RuntimeEntity[];
  /** 只含看得到的 dashboard 頁引用到的 dashboard，DSL 原樣。 */
  dashboards: Record<string, unknown>[];
}
