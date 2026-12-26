import type { UserRef } from "./projects";

/**
 * 使用者、部門、角色管理（規格書 6.3；任務 #6）。
 * 後端對應：apps/api/app/schemas/users.py、departments.py、roles.py。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 */

/** 分頁列表回應 `meta`。 */
export interface PageMeta {
  page: number;
  page_size: number;
  total: number;
}

/** 管理 API 會用到的錯誤代碼（後端 `ErrorCode`）。 */
export const AdminErrorCode = {
  FORBIDDEN: "FORBIDDEN",
  NOT_FOUND: "NOT_FOUND",
  CONFLICT: "CONFLICT",
  VALIDATION_ERROR: "VALIDATION_ERROR",
} as const;

/** CSV 匯入錯誤的 `error.details` 項目；`row` 是檔案行號（標題列為 1）。 */
export interface ImportProblem {
  row: number;
  field: string;
  message: string;
}

export type UserStatus = "active" | "disabled";

export interface DepartmentSummary {
  id: string;
  code: string;
  name: string;
}

export interface RoleSummary {
  code: string;
  name: string;
}

/** GET /users 的項目、GET /users/{id}、POST／PATCH 的回應。 */
export interface UserItem {
  id: string;
  employee_no: string;
  username: string;
  email: string;
  status: UserStatus | (string & {});
  password_login_enabled: boolean;
  sso_bound: boolean;
  department: DepartmentSummary;
  roles: RoleSummary[];
  last_login_at: string | null;
  created_at: string;
}

export interface UserCreate {
  employee_no: string;
  username: string;
  email: string;
  department_id: string;
  role_codes: string[];
  password?: string | null;
  password_login_enabled?: boolean | null;
}

export interface UserUpdate {
  username?: string;
  email?: string;
  department_id?: string;
  status?: UserStatus;
  password_login_enabled?: boolean;
  role_codes?: string[];
  password?: string;
}

export type UserSortKey =
  | "employee_no"
  | "username"
  | "email"
  | "status"
  | "department"
  | "created_at"
  | "last_login_at";

/** POST /users/import 的 data。 */
export interface ImportResult {
  created: number;
}

/** GET /departments 的項目：依階層深度優先排序，`depth` 供縮排。 */
export interface DepartmentItem {
  id: string;
  code: string;
  name: string;
  parent_id: string | null;
  depth: number;
  user_count: number;
  child_count: number;
  /** 部門主管；沒設定為 null。 */
  manager: UserRef | null;
}

export interface DepartmentCreate {
  code: string;
  name: string;
  parent_id?: string | null;
}

/** 有帶 `parent_id`（含 null＝移到頂層）才會更新上層。 */
export interface DepartmentUpdate {
  code?: string;
  name?: string;
  parent_id?: string | null;
  /** 有帶才更新主管（null＝清除）；停用的使用者 409、找不到 422。 */
  manager_user_id?: string | null;
}

export interface PermissionItem {
  code: string;
  description: string | null;
}

export interface RoleItem {
  id: string;
  code: string;
  name: string;
  /** 內建角色：唯讀、不可刪除。 */
  builtin: boolean;
  permissions: string[];
  user_count: number;
}

export interface RoleCreate {
  code: string;
  name: string;
  permission_codes?: string[];
}

export interface RoleUpdate {
  name: string;
}

export interface RolePermissionsUpdate {
  permission_codes: string[];
}
