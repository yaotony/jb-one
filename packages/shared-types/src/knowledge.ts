/**
 * 知識庫（任務 #70）。
 * 後端對應：apps/api 的 knowledge 模組（schemas）。
 * 兩邊欄位必須一致；改任何一邊都要同步另一邊。
 */

export type KnowledgeClassification = "public" | "internal" | "confidential";
export type KnowledgeStatus = "active" | "disabled" | "deleted";
export type KnowledgeProcessingStatus = "pending" | "processing" | "ready" | "failed";

export const KNOWLEDGE_CLASSIFICATION_LABELS: Record<KnowledgeClassification, string> = {
  public: "公開",
  internal: "內部",
  confidential: "機密",
};

export const KNOWLEDGE_STATUS_LABELS: Record<KnowledgeStatus, string> = {
  active: "啟用",
  disabled: "停用",
  deleted: "已刪除",
};

export const KNOWLEDGE_PROCESSING_LABELS: Record<KnowledgeProcessingStatus, string> = {
  pending: "等待處理",
  processing: "處理中",
  ready: "可用",
  failed: "失敗",
};

/** GET /knowledge/documents 的項目，以及 POST／PATCH／DELETE／versions／reprocess 的回應。 */
export interface KnowledgeDocument {
  id: string;
  title: string;
  filename: string;
  /** null = 全公司 */
  department_id: string | null;
  department_name: string | null;
  classification: KnowledgeClassification;
  status: KnowledgeStatus;
  version: number;
  indexed_version: number | null;
  mime_type: string;
  size_bytes: number;
  processing_status: KnowledgeProcessingStatus;
  processing_error: string | null;
  chunk_count: number;
  hit_count: number;
  last_hit_at: string | null;
  cloud_allowed: boolean;
  /** false 表示分級設定為不送雲端，這份文件不可被 AI 使用。 */
  ai_usable: boolean;
  /** 目前是否會被檢索命中。 */
  searchable: boolean;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeDepartmentOption {
  id: string;
  name: string;
  /** 供縮排顯示 */
  depth: number;
}

/** GET /knowledge/options */
export interface KnowledgeOptions {
  departments: KnowledgeDepartmentOption[];
  /** true 才顯示「全公司」選項（Department Admin 為 false）。 */
  allow_company_wide: boolean;
  classifications: KnowledgeClassification[];
  /** 這些分級不送雲端：上傳後不可被 AI 使用。 */
  cloud_blocked_classifications: string[];
  max_upload_bytes: number;
  /** 例如 [".pdf", ".docx"] */
  accepted_extensions: string[];
}

export interface KnowledgeTopDocument {
  id: string;
  title: string;
  hit_count: number;
  last_hit_at: string | null;
}

/** GET /knowledge/stats */
export interface KnowledgeStats {
  total_documents: number;
  by_status: { active: number; disabled: number };
  by_processing_status: { pending: number; processing: number; ready: number; failed: number };
  never_hit_documents: number;
  ai_unusable_documents: number;
  top_documents: KnowledgeTopDocument[];
}

/** POST /knowledge/search 的結果項目。 */
export interface KnowledgeHit {
  chunk_id: string;
  document_id: string;
  document_title: string;
  document_version: number;
  ordinal: number;
  content: string;
  score: number;
  classification: KnowledgeClassification;
  department_id: string | null;
}

/** PATCH /knowledge/documents/{id}：欄位皆可選；`department_id: null` = 全公司；`status` 只能啟用／停用。 */
export interface KnowledgeDocumentUpdate {
  title?: string;
  department_id?: string | null;
  classification?: KnowledgeClassification;
  status?: "active" | "disabled";
}

export interface KnowledgeSearchRequest {
  query: string;
  project_id?: string;
  limit?: number;
}
