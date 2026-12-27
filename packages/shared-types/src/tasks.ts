/**
 * AI 任務、SSE 事件、規格文件的型別（P2-c，#27）。
 * 後端對應：apps/api/app/schemas/tasks.py（`POST /api/v1/ai/generate`、`/api/v1/ai/tasks/{id}`、
 * `/api/v1/ai/tasks/{id}/logs`、`POST /api/v1/ai/events/ticket`、`/api/v1/projects/{id}/events`、
 * `/api/v1/ai/tasks/{id}/events`、`/api/v1/projects/{id}/specifications`、`/api/v1/specifications/{id}`）
 * 與 apps/api/app/services/task_events.py（SSE 事件 payload）。
 */

import type { BuildCheck, BuildStatus, BuildTrigger } from "./code-services";
import type { Message } from "./conversations";
import type { QaCaseCompletedPayload, QaCompletedPayload, QaStartedPayload } from "./qa";

/** 任務狀態機（#24）；cancelled／handed_over 由 `/ai/tasks/{id}/cancel`、`/handover` 產生（#29）。 */
export type TaskStatus =
  | "queued"
  | "running"
  | "waiting_user"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "handed_over"
  | "not_implemented"
  /** 程式碼階段因服務合約沒有任何服務而略過（不參與彙總） */
  | "skipped";

export type DocumentType =
  | "prd"
  | "srs"
  | "user_stories"
  | "acceptance_criteria"
  | "business_rules"
  | "structured"
  /** 服務合約（SERVICE_CONTRACT.md；`structured` 為 {@link ServiceContractDocument}，P4-d） */
  | "service_contract";

/** 任務失敗的原因代碼（#29）；`TASK_FAILURE_REASONS` 有對應的標題與建議。 */
export type TaskFailureCode =
  | "budget_exceeded"
  | "timeout"
  | "provider_unavailable"
  | "provider_error"
  | "attachment_parse_failed"
  | "monthly_budget_exceeded"
  | "agent_error"
  | "queue_unavailable"
  /** Metadata 生成（#86）：AI 多次修正仍交不出合格的應用定義 */
  | "dsl_invalid"
  /** 測試環境 dry-run 發現破壞性的資料結構變更 */
  | "deploy_rejected"
  /** 部署到測試環境失敗 */
  | "deploy_failed"
  /** QA 測試沒有通過（P5-b1 #75）：應用已部署到測試環境可試用，但不能申請發布 */
  | "qa_failed"
  /** QA 環境無法使用（平台問題，不是應用的錯誤） */
  | "qa_error"
  /** 自動化流程（P6-g2 #72）：AI 多次修正仍交不出合格的自動化流程 */
  | "automation_invalid";

export interface TaskError {
  /** 原因代碼（TaskFailureCode；舊資料可能是其他字串） */
  code: TaskFailureCode | (string & {});
  /** 給使用者看的原因 */
  message: string;
  stage: string | null;
  /** 下一步建議 */
  suggestion?: string | null;
  /** 原始錯誤代碼（AI_PROVIDER_UNAVAILABLE、AI_TASK_TIMEOUT…），追查用 */
  detail_code?: string | null;
}

/**
 * 失敗原因的人話對照表。後端同一份在 apps/api/app/services/task_failures.py（兩邊要一起改）。
 */
export const TASK_FAILURE_REASONS: Record<TaskFailureCode, { title: string; suggestion: string }> = {
  budget_exceeded: {
    title: "Token 預算用完",
    suggestion: "需求內容太多或來回修正太多次。請把需求拆小後重新送出；需要更多預算請聯絡資訊中心。",
  },
  timeout: {
    title: "模型逾時",
    suggestion: "模型在時限內沒有完成。通常是暫時性的，請按「重新執行」；持續發生請聯絡資訊中心。",
  },
  provider_unavailable: {
    title: "供應商暫時不可用",
    suggestion: "模型供應商暫時無法使用，請稍等幾分鐘後按「重新執行」。",
  },
  provider_error: {
    title: "模型呼叫失敗",
    suggestion: "模型拒絕了這次請求，重新執行通常無效；請聯絡資訊中心檢查模型設定。",
  },
  attachment_parse_failed: {
    title: "文件解析失敗",
    suggestion: "附件無法讀取。請確認檔案沒有損壞或加密，改用 PDF、Word 或純文字重新上傳後再送出。",
  },
  monthly_budget_exceeded: {
    title: "本月成本已達上限",
    suggestion: "本月 AI 成本已達平台上限，新的任務暫停。請聯絡資訊中心調整上限，或下個月再送出。",
  },
  agent_error: {
    title: "Agent 無法完成",
    suggestion: "請依訊息調整需求後按「重新執行」；持續發生請聯絡資訊中心。",
  },
  queue_unavailable: {
    title: "背景工作佇列無法使用",
    suggestion: "任務沒有開始執行，請稍後按「重新執行」；持續發生請聯絡資訊中心。",
  },
  dsl_invalid: {
    title: "應用定義沒有通過驗證",
    suggestion:
      "AI 多次修正仍不合格。請把需求描述得更具體（實體欄位、角色、流程），或拆小範圍後按「重新執行」；訊息列出了出錯的位置。",
  },
  deploy_rejected: {
    title: "有破壞性的資料結構變更",
    suggestion:
      "測試環境只允許新增欄位或資料表。請在對話說明改成「新增欄位、保留舊欄位」後重新生成，或到應用頁重設測試資料。",
  },
  deploy_failed: {
    title: "部署到測試環境失敗",
    suggestion: "通常是暫時性的，請稍後按「重新執行」；持續發生請聯絡資訊中心。",
  },
  qa_failed: {
    title: "QA 測試沒有通過",
    suggestion:
      "應用已部署到測試環境可以試用，但不能申請發布。請依失敗的案例調整需求或程式碼服務後，在應用的「測試」分頁重新執行 QA。",
  },
  qa_error: {
    title: "QA 環境無法使用",
    suggestion: "這是平台問題，不是應用的錯誤。請稍後在應用的「測試」分頁重新執行 QA；持續發生請聯絡資訊中心。",
  },
  automation_invalid: {
    title: "自動化流程沒有通過驗證",
    suggestion:
      "應用已部署到測試環境可以使用，只有自動化流程沒有產生。請把通知、排程或串接的需求描述得更具體後按「重新執行」，或到自動化中心手動建立流程。",
  },
};

export interface TaskUsage {
  input_tokens: number;
  output_tokens: number;
  /** NT$，小數 4 位（只用於顯示） */
  cost_twd: number;
}

export interface AgentTask {
  id: string;
  /** A12 維運診斷任務沒有專案（null） */
  project_id: string | null;
  conversation_id: string | null;
  parent_task_id: string | null;
  agent_code: string;
  task_type: string;
  /** 子任務的階段代碼（requirement、architecture…）；父任務為 null */
  stage: string | null;
  name: string;
  order_index: number;
  implemented: boolean;
  status: TaskStatus;
  error: TaskError | null;
  /** 排隊中時有 `queue_position`（第幾位，#29） */
  result: Record<string, unknown> | null;
  budget_tokens: number;
  timeout_seconds: number;
  max_retries: number;
  retry_count: number;
  cancel_requested: boolean;
  created_by: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  /** 父任務是自己加全部子任務的合計 */
  usage: TaskUsage;
  children: AgentTask[];
  /** 父任務最新事件 id；訂閱 SSE 時帶上可接續 */
  last_event_id: number | null;
}

export interface GenerateRequest {
  project_id: string;
  conversation_id?: string | null;
  request: string;
  attachment_ids?: string[];
}

export interface GenerateResult {
  task_id: string;
  conversation_id: string;
  /** 這次需求的使用者訊息（已寫入對話） */
  message: Message;
  estimated_steps: number;
  task: AgentTask;
}

/**
 * Agent 這次執行檢索到的知識文件（#64；取自執行日誌的 `knowledge_search` 紀錄，不含段落全文）。
 * 後端對應：apps/api/app/schemas/tasks.py 的 `KnowledgeLogHit`。
 */
export interface KnowledgeLogHit {
  document_id: string;
  chunk_id: string;
  title: string;
  /** 相似度 0～1；同一份文件多個段落命中時取最高分 */
  score: number;
}

/**
 * 產出文件引用的知識庫來源（#64）：`structured.citations`，也是五份 Markdown 文件末尾「## 引用來源」的來源。
 * 純問答任務的 `result.citations` 同形。
 */
export interface RequirementCitation {
  document_id: string;
  chunk_id: string;
  title: string;
}

export interface TaskExecution {
  id: string;
  task_id: string;
  stage: string | null;
  agent_code: string;
  attempt: number;
  model_name: string | null;
  token_input: number;
  token_output: number;
  cost_twd: number;
  engine_version: string;
  status: string;
  /** 每筆 {at, type: status|step|llm_call|llm_error|tool|warning, ...} */
  log: Record<string, unknown>[];
  /** 這次執行檢索到的知識文件（#64）；沒檢索或沒命中為空陣列 */
  knowledge: KnowledgeLogHit[];
  started_at: string;
  completed_at: string | null;
}

/**
 * 任務管理列表的一列（`GET /ai/tasks`、`/ai/tasks/{id}/overview`，#31）：只有父任務；
 * Token、成本由所有階段的 `agent_executions` 彙總。
 */
export interface TaskListItem {
  id: string;
  /** A12 維運診斷任務沒有專案（null） */
  project_id: string | null;
  project_name: string | null;
  /** A12 診斷任務對應的異常紀錄 */
  incident_id: string | null;
  /** generate（AI 生成）或 diagnose（A12 異常診斷） */
  task_type?: string;
  created_by: string | null;
  creator_username: string | null;
  creator_employee_no: string | null;
  /** 父任務的 Agent（Orchestrator，A01） */
  agent_code: string;
  /** 目前（或最後）執行的階段 Agent；沒有可執行階段時為 null */
  current_agent_code: string | null;
  current_stage: string | null;
  current_stage_name: string | null;
  name: string;
  status: TaskStatus;
  error: TaskError | null;
  cancel_requested: boolean;
  retry_count: number;
  max_retries: number;
  /** 排隊中時第幾位 */
  queue_position: number | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_twd: number;
}

/** `GET /ai/tasks` 的排序欄位（前面加 `-` 為由大到小）。 */
export type TaskListSort =
  | "created_at"
  | "started_at"
  | "completed_at"
  | "status"
  | "project"
  | "input_tokens"
  | "output_tokens"
  | "cost_twd";

export interface EventTicket {
  ticket: string;
  expires_in: number;
}

/** draft 草稿；confirmed 已確認（同專案同類型只有一份，Phase 3 只讀它）；superseded 已被新確認版取代（#28） */
export type SpecificationStatus = "draft" | "confirmed" | "superseded";

export interface SpecificationItem {
  id: string;
  project_id: string;
  conversation_id: string | null;
  source_task_id: string | null;
  document_type: DocumentType;
  /** PRD.md、SRS.md…、REQUIREMENTS.json */
  filename: string;
  version: number;
  status: SpecificationStatus;
  /** 同對話同類型的上一版（修改指令產生的新版本） */
  supersedes_id?: string | null;
  confirmed_at?: string | null;
  confirmed_by?: string | null;
  created_at: string;
}

/** `GET /projects/{id}/specifications` 的篩選（#28）；有 status 或 version 時預設列全部版本。 */
export interface SpecificationFilter {
  conversation_id?: string | null;
  type?: DocumentType;
  status?: SpecificationStatus;
  version?: number;
  latest?: boolean;
}

/** AI 記得的專案摘要（`GET /projects/{id}/context`，#28）。 */
export interface ProjectContext {
  project_id: string;
  /** 還沒有摘要時是空字串 */
  summary: string;
  token_estimate: number;
  /** 最後一次更新摘要的任務；手動重新整理為 null */
  source_task_id: string | null;
  updated_at: string | null;
  max_tokens: number;
  max_messages: number;
  summary_max_tokens: number;
  /** 組裝上下文時帶入的文件：各類型已確認版，沒有就最新版 */
  documents: SpecificationItem[];
}

export interface Specification extends SpecificationItem {
  content: string | null;
  structured: Record<string, unknown> | null;
}

// ---- SSE 事件（`event:` 欄位＝event_type；`id:`＝task_events.id） ----

export type TaskEventType =
  | "task.status"
  | "stage.started"
  | "stage.completed"
  | "stage.failed"
  | "message.created"
  | "document.created"
  | "usage.updated"
  /** Metadata 階段完成後的產出卡（#86） */
  | "artifact.created"
  /** 程式碼階段開了 PR（P4-e #53） */
  | "pr.opened"
  /** 程式碼服務建置（P4-c #51；`build.check` 為每項檢查的結果） */
  | "build.started"
  | "build.check"
  | "build.completed"
  | "build.failed"
  /** 合併閘門把 PR 合併到 main（P4-f #54） */
  | "pr.merged"
  /** 測試環境部署成功／健康檢查失敗後自動退回上一版（P4-f #54） */
  | "deploy.completed"
  | "deploy.rolled_back"
  /** 發布申請與手動回復（P5-e2 #77）；畫面不處理，給訂閱者（n8n）用 */
  | "release.requested"
  | "release.approved"
  | "release.rejected"
  | "release.deploying"
  | "release.deployed"
  | "release.failed"
  | "rollback.started"
  | "rollback.completed"
  /** QA 自動測試（P5-b1 #75）：開始、每批案例完成、結束 */
  | "qa.started"
  | "qa.case.completed"
  | "qa.completed"
  | "heartbeat";

export interface TaskStatusPayload {
  task_id: string;
  parent_task_id: string | null;
  conversation_id: string | null;
  stage: string | null;
  status: TaskStatus;
  error: TaskError | null;
  /** 因同時執行上限排隊時是第幾位（#29）；沒有排隊為 null（舊事件沒有這個欄位） */
  queue_position?: number | null;
  /** 子任務轉 waiting_user 時 Agent 提出的釐清問題（#28） */
  questions?: string[];
  /** 等待原因：`confirm_contract` 等 Owner 確認服務合約（P4-d）；`confirm_documents` 等確認需求文件再開始生成（#86） */
  waiting_reason?: string | null;
  /** 待確認的服務合約文件 id（waiting_reason 為 confirm_contract 時） */
  contract_id?: string | null;
  /** 等待原因為 `secrets`（等待憑證，P4-f #54）時，還沒設定的憑證名稱 */
  missing_secrets?: string[];
}

export interface StagePayload extends TaskStatusPayload {
  agent_code: string;
  name: string;
  order_index: number;
  /** stage.started 才有：這個階段的流程節點（進度清單） */
  steps?: { key: string; label: string }[];
  result?: Record<string, unknown> | null;
}

export interface UsagePayload {
  task_id: string;
  parent_task_id: string;
  stage: string;
  step: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  cost_twd: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cost_twd: number;
  budget_tokens: number;
  used_tokens: number;
}

export interface MessageCreatedPayload {
  message: Message;
}

export interface DocumentCreatedPayload {
  task_id: string;
  parent_task_id: string;
  specification: SpecificationItem;
}

/** Metadata 階段產出卡的種類（#86）。 */
export type GenerationArtifactKind = "app_skeleton" | "data_model" | "pages" | "approvals" | "app_version";

/** 產出卡（#86）：由程式從 DSL 片段整理，不靠模型；存在子任務 `result.artifact`。 */
export interface GenerationArtifact {
  kind: GenerationArtifactKind | (string & {});
  title: string;
  summary: string;
  counts: Record<string, number>;
  items: { label: string; detail: string }[];
  /** app_version 卡才有：`/apps/<code>` */
  link: string | null;
}

/** `artifact.created`：Metadata 階段完成後推送的產出卡（#86）。 */
export interface ArtifactCreatedPayload {
  task_id: string;
  parent_task_id: string;
  conversation_id: string | null;
  stage: string;
  agent_code: string;
  artifact: GenerationArtifact;
}

/** `pr.opened`：程式碼階段（後端／前端子任務）在應用 repo 開了 PR。 */
export interface PrOpenedPayload {
  task_id: string;
  parent_task_id: string;
  stage: string;
  /** 服務名稱 */
  service: string;
  pr_number: number;
  pr_url: string | null;
  branch: string | null;
}

/** `build.*` 事件裡的建置摘要（`emit_build_event`）。 */
export interface BuildEventSummary {
  build_id: string;
  service_id: string;
  service_name: string;
  application_id: string;
  status: BuildStatus;
  trigger: BuildTrigger;
  attempt: number;
  git_branch: string;
  git_commit: string;
  pr_number: number | null;
  image_digest: string | null;
  duration_ms: number | null;
  error_code: string | null;
  error_message: string | null;
  failed_checks: string[];
}

export interface BuildEventPayload {
  build: BuildEventSummary;
}

export interface BuildCheckEventPayload extends BuildEventPayload {
  check: BuildCheck;
}

/** `pr.merged`：測試環境部署階段用平台的管理 token 把 PR 合併到 main（P4-f #54）。 */
export interface PrMergedPayload {
  task_id: string;
  parent_task_id: string;
  stage: string;
  service: string;
  pr_number: number;
  pr_url: string | null;
  merge_commit: string;
}

/** `deploy.completed`：部署成功（`environment` 標明測試或正式）（AI 任務觸發時 task_id 是部署子任務；手動部署為 null）。 */
export interface DeployCompletedPayload {
  environment?: "test" | "production";
  deployment_id: string;
  application_id: string;
  app_version_id: string;
  version: number;
  /** 回復部署時：從哪個版本切回來 */
  rollback_from: string | null;
  /** 這次啟動（或沿用）的程式碼服務名稱 */
  services: string[];
}

/** `deploy.rolled_back`：新版本的服務起不來或健康檢查失敗，平台已自動退回上一版。 */
export interface DeployRolledBackPayload {
  environment?: "test" | "production";
  application_id: string;
  failed_deployment_id: string;
  /** 回復那一筆部署 */
  deployment_id: string;
  from_version: number;
  to_version: number;
  to_app_version_id: string;
  /** 回復部署本身的結果（succeeded／failed） */
  result: string;
  reason: string | null;
  error_code: string | null;
}

interface EventBase<T extends TaskEventType, P> {
  id: number;
  /** 手動建置不屬於任何 AI 任務，`build.*` 事件的 `task_id` 為 null */
  task_id: string | null;
  project_id: string;
  event_type: T;
  payload: P;
  created_at: string;
}

export type TaskEvent =
  | EventBase<"task.status", TaskStatusPayload>
  | EventBase<"stage.started", StagePayload>
  | EventBase<"stage.completed", StagePayload>
  | EventBase<"stage.failed", StagePayload>
  | EventBase<"usage.updated", UsagePayload>
  | EventBase<"message.created", MessageCreatedPayload>
  | EventBase<"document.created", DocumentCreatedPayload>
  | EventBase<"artifact.created", ArtifactCreatedPayload>
  | EventBase<"pr.opened", PrOpenedPayload>
  | EventBase<"build.started", BuildEventPayload>
  | EventBase<"build.check", BuildCheckEventPayload>
  | EventBase<"build.completed", BuildEventPayload>
  | EventBase<"build.failed", BuildEventPayload>
  | EventBase<"pr.merged", PrMergedPayload>
  | EventBase<"deploy.completed", DeployCompletedPayload>
  | EventBase<"deploy.rolled_back", DeployRolledBackPayload>
  | EventBase<"qa.started", QaStartedPayload>
  | EventBase<"qa.case.completed", QaCaseCompletedPayload>
  | EventBase<"qa.completed", QaCompletedPayload>;

/** 父任務 `result.code_status`：建置通過待合併（P4-e #53；自動合併停用時）、已部署到測試環境（P4-f #54）。 */
export type CodeStatus = "awaiting_merge" | "deployed" | (string & {});

/** 父任務 `result.pull_requests` 的一筆（建置通過、待合併）。 */
export interface CodePullRequest {
  service: string;
  kind: "api" | "page";
  pr_number: number;
  pr_url: string | null;
  branch: string | null;
  build_id: string;
  attempt: number;
  commit: string;
}

// ---- 服務合約（Architect Agent 的產出，`GET /specifications/{id}` 的 `structured`；P4-d） ----

export interface ContractEndpoint {
  method: string;
  path: string;
  summary: string;
}

export interface ContractRoute {
  path: string;
  title: string;
}

export interface ContractTable {
  name: string;
  purpose: string;
}

export interface ContractService {
  name: string;
  kind: "api" | "page";
  /** new 新增；existing 修改既有服務 */
  change: "new" | "existing";
  title: string;
  purpose: string;
  /** 為什麼 Application DSL 做不到 */
  rationale: string;
  requirement_refs: string[];
  endpoints: ContractEndpoint[];
  /** page 服務才有 */
  routes: ContractRoute[];
  /** page 服務要呼叫的 api 服務名稱 */
  api_service: string | null;
  tables: ContractTable[];
  required_secrets: string[];
}

export interface ServiceContractDocument {
  schema_version: number;
  /** new 第一版；revision 依修改意見重做 */
  mode: "new" | "revision";
  summary: string;
  /** 由 Application DSL 涵蓋的需求說明 */
  dsl_scope: string[];
  services: ContractService[];
  /** revision 時說明這版改了什麼 */
  change_summary: string;
  open_questions: string[];
}
