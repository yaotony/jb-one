/**
 * 稽核查詢（`GET /api/v1/audit-logs`；任務 #8）。
 * 後端對應：apps/api/app/schemas/audit.py。兩邊欄位必須一致。
 */

export interface AuditActor {
  id: string;
  username: string;
  employee_no: string;
}

export interface AuditLogItem {
  id: string;
  created_at: string;
  /** 系統事件（沒有操作者）為 null。 */
  user: AuditActor | null;
  /** 例如 `auth.login.failed`、`project.archive`。 */
  action: string;
  resource_type: string;
  resource_id: string | null;
  ip: string | null;
  request_id: string | null;
  /** 已由後端遮蔽 password、token、cookie 等欄位。 */
  details: Record<string, unknown>;
}

export type AuditSortKey = "created_at" | "action" | "resource_type";
