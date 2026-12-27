/**
 * Project、專案成員、Dashboard 數字的型別。
 * 後端對應：apps/api/app/schemas/project.py（`/api/v1/projects`、`/api/v1/dashboard/summary`）。
 */

/** 專案狀態；`archived` 是封存（DELETE），預設不出現在列表。 */
export type ProjectStatus = "active" | "published" | "archived";

/** 專案成員角色（ADR-0010）。 */
export type ProjectMemberRole = "owner" | "member";

export interface DepartmentRef {
  id: string;
  code: string;
  name: string;
}

export interface UserRef {
  id: string;
  employee_no: string;
  username: string;
}

export interface Project {
  id: string;
  name: string;
  description: string | null;
  status: ProjectStatus;
  department: DepartmentRef;
  owner: UserRef;
  member_count: number;
  /** 目前使用者的成員角色；不是成員（例如管理者、Auditor）時為 null。 */
  my_role: ProjectMemberRole | null;
  /** 能否修改、封存、異動成員（owner 成員與管理者；Auditor 為 false）。 */
  can_write: boolean;
  created_at: string;
  updated_at: string;
}

/** `GET /projects` 的 `meta`。 */
export interface ProjectListMeta {
  page: number;
  page_size: number;
  total: number;
}

export interface CreateProjectRequest {
  name: string;
  description?: string | null;
  /** 預設為建立者所屬部門。 */
  department_id?: string | null;
}

export interface UpdateProjectRequest {
  name?: string;
  description?: string | null;
}

export interface ProjectMember {
  user_id: string;
  employee_no: string;
  username: string;
  email: string;
  role: ProjectMemberRole;
  created_at: string;
}

/** `user_id` 與 `employee_no` 擇一提供。 */
export interface AddProjectMemberRequest {
  user_id?: string;
  employee_no?: string;
  role?: ProjectMemberRole;
}

/** `GET /dashboard/summary` 的 data。`users_count` 只有管理者的回應才有（欄位不存在，不是 null）。 */
/** `GET /dashboard/summary`：沒有資料來源或沒有權限的欄位整個不出現（不是 0、不是 null）。 */
export interface DashboardSummary {
  projects_count: number;
  /** 只有管理者 */
  users_count?: number;
  /** 我看得到的專案中，排隊或執行中的 AI 任務數（有 conversations.read） */
  ai_tasks_running?: number;
  /** 我是成員、狀態為 waiting_user 的對話數（有 conversations.read） */
  conversations_waiting_me?: number;
  /** 本月模型成本 NT$（只有 ai.usage.read） */
  ai_cost_month_twd?: number;
  /** 本月成本佔每月上限的百分比（只有 ai.usage.read） */
  ai_budget_pct?: number;
  /** 近 7 日結束的任務（只有 ai.usage.read） */
  ai_tasks_7d?: { succeeded: number; failed: number };
  /** 最後結束（成功或失敗）的一次資料庫備份（有 ops.backups.read 且有紀錄才有，#46） */
  last_backup?: LastBackup;
  /** 未關閉異常數（依嚴重度）；有 ops.incidents.read 才有，0 筆也回（#56） */
  open_incidents?: { open_total: number; by_severity: Record<"critical" | "high" | "medium" | "low", number> };
  /** 我看得到的應用本月（台灣時間）QA 通過率 0～100；本月沒有計入的執行為 null；看不到應用時欄位不出現（P5-f #78） */
  qa_pass_rate_month?: number | null;
  /** 我看得到的應用本月成功的部署數（不含回復），依環境 */
  deployments_month?: { test: number; production: number };
  /** 我看得到的應用本月回復部署數（所有環境）：自動與手動 */
  rollbacks_month?: { auto: number; manual: number };
  /** 「等我簽核」：所有應用等我處理的簽核數；runtime 取不到時不出現（#84） */
  approvals_waiting_me?: number;
  /** 「我的應用」：我有角色、已部署到測試環境的應用數；runtime 取不到時不出現（#84） */
  my_apps_count?: number;
}

/** Dashboard「最近一次備份」。 */
export interface LastBackup {
  id: string;
  kind: "postgres" | "gitea";
  status: "succeeded" | "failed";
  started_at: string | null;
  finished_at: string;
  /** 備份檔大小（位元組）；失敗時為 null */
  size_bytes: number | null;
}
