/**
 * 自動化流程（P6-b，#62）。後端對應：apps/api/app/schemas/automation.py。
 * 列表的 `meta` 是 `PageMeta`（admin.ts）加上 `schedule_timezone`（cron 以這個時區解讀）。
 */

/** 自動化流程 API 的錯誤代碼（後端 `ErrorCode`）。 */
export const AutomationErrorCode = {
  /** 定義含有不在白名單的節點；`details` 是 `NodeNotAllowedDetail[]`（列出全部違規） */
  AUTOMATION_NODE_NOT_ALLOWED: "AUTOMATION_NODE_NOT_ALLOWED",
  /** 定義格式錯誤或觸發節點不是剛好一個；`details` 是 `DefinitionProblem[]` */
  AUTOMATION_DEFINITION_INVALID: "AUTOMATION_DEFINITION_INVALID",
  /** 啟用時推送到 n8n 失敗（502），狀態不變 */
  N8N_SYNC_FAILED: "N8N_SYNC_FAILED",
  /** 尚未設定 N8N_API_KEY（503） */
  N8N_NOT_CONFIGURED: "N8N_NOT_CONFIGURED",
} as const;

export interface NodeNotAllowedDetail {
  name: string;
  type: string;
}

export interface DefinitionProblem {
  /** 第幾個節點（0 起算）；整體問題為 null */
  index: number | null;
  problem: string;
}

export type FlowStatus = "draft" | "active" | "disabled";
export type FlowSource = "manual" | "agent";
export type RunStatus = "queued" | "running" | "succeeded" | "failed";

export interface FlowProjectRef {
  id: string;
  name: string;
}

export interface FlowCreatorRef {
  id: string;
  username: string;
}

export interface FlowLastRun {
  id: string;
  status: RunStatus;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

/** n8n workflow JSON（nodes、connections、settings）。 */
export type FlowDefinition = Record<string, unknown>;

export interface FlowData {
  id: string;
  project: FlowProjectRef;
  name: string;
  description: string | null;
  trigger_event_type: string;
  /** 只有 `schedule.tick` 有值（5 欄位） */
  cron: string | null;
  status: FlowStatus;
  source: FlowSource;
  current_version: number;
  /** 推送到 n8n、目前在跑的版本；未啟用過為 null */
  active_version: number | null;
  n8n_workflow_id: string | null;
  /** 排程型流程的下次觸發時間（ISO 8601，UTC） */
  next_run_at: string | null;
  last_run: FlowLastRun | null;
  can_manage: boolean;
  created_by: FlowCreatorRef | null;
  activated_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface FlowCreate {
  name: string;
  description?: string | null;
  trigger_event_type: string;
  cron?: string | null;
  definition: unknown;
  note?: string | null;
}

/** 只送要改的欄位；改定義請用 `VersionCreate`。 */
export interface FlowUpdate {
  name?: string;
  description?: string | null;
  trigger_event_type?: string;
  cron?: string | null;
}

export interface VersionCreate {
  definition: unknown;
  note?: string | null;
}

export interface VersionData {
  id: string;
  flow_id: string;
  version: number;
  node_types: string[];
  node_count: number;
  note: string | null;
  created_by: FlowCreatorRef | null;
  created_at: string;
}

export interface VersionDetail extends VersionData {
  definition: FlowDefinition;
}

export interface RunData {
  id: string;
  flow_id: string;
  flow_version: number | null;
  event_id: string | null;
  event_type: string | null;
  n8n_execution_id: string | null;
  status: RunStatus;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  rerun_of: string | null;
  created_at: string;
}

export interface AutomationCatalog {
  event_types: { code: string; label: string }[];
  allowed_node_types: string[];
  trigger_node_types: string[];
  schedule_timezone: string;
}

export interface DisableAllResult {
  disabled_count: number;
  flow_ids: string[];
  n8n_failed: { flow_id: string; message: string }[];
}

/** `POST /automation-flows/{id}/deactivate` 的 `meta`：n8n 停用失敗時 `n8n_synced=false`。 */
export interface DeactivateMeta {
  n8n_synced: boolean;
  n8n_error: string | null;
}
