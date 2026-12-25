import type {
  KnowledgeClassification,
  KnowledgeDocument,
  KnowledgeDocumentUpdate,
  KnowledgeHit,
  KnowledgeOptions,
  KnowledgeProcessingStatus,
  KnowledgeSearchRequest,
  KnowledgeStats,
  KnowledgeStatus,
  PageMeta,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/** 知識庫 API 的呼叫函式（任務 #70）。一律走 `authFetch`。 */
const BASE = "/api/v1/knowledge";

const enc = encodeURIComponent;

function jsonBody(method: string, body: unknown): RequestInit {
  return { method, body: JSON.stringify(body), headers: { "Content-Type": "application/json" } };
}

export interface ListKnowledgeQuery {
  page?: number;
  pageSize?: number;
  status?: Exclude<KnowledgeStatus, "deleted"> | "";
  classification?: KnowledgeClassification | "";
  processingStatus?: KnowledgeProcessingStatus | "";
  q?: string;
}

export type KnowledgePage = { items: KnowledgeDocument[]; meta: PageMeta };

export const getKnowledgeOptions = (options?: ApiClientOptions) =>
  authFetch<KnowledgeOptions>(`${BASE}/options`, {}, options);

export async function listKnowledgeDocuments(
  query: ListKnowledgeQuery = {},
  options?: ApiClientOptions,
): Promise<ApiResult<KnowledgePage>> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.pageSize ?? 20));
  if (query.status) params.set("status", query.status);
  if (query.classification) params.set("classification", query.classification);
  if (query.processingStatus) params.set("processing_status", query.processingStatus);
  if (query.q?.trim()) params.set("q", query.q.trim());
  const result = await authFetch<KnowledgeDocument[]>(`${BASE}/documents?${params}`, {}, options);
  if (!result.ok) return result;
  const meta: PageMeta = {
    page: Number(result.meta.page ?? 1),
    page_size: Number(result.meta.page_size ?? 20),
    total: Number(result.meta.total ?? 0),
  };
  return { ...result, data: { items: result.data, meta } };
}

export interface UploadKnowledgeInput {
  file: File;
  title: string;
  /** 空字串 = 全公司 */
  departmentId: string;
  classification: KnowledgeClassification;
}

/** multipart：不自己設 Content-Type，交給瀏覽器帶 boundary。 */
export function uploadKnowledgeDocument(input: UploadKnowledgeInput, options?: ApiClientOptions) {
  const form = new FormData();
  form.append("file", input.file, input.file.name);
  form.append("title", input.title);
  form.append("department_id", input.departmentId);
  form.append("classification", input.classification);
  return authFetch<KnowledgeDocument>(`${BASE}/documents`, { method: "POST", body: form }, options);
}

export const getKnowledgeDocument = (id: string, options?: ApiClientOptions) =>
  authFetch<KnowledgeDocument>(`${BASE}/documents/${enc(id)}`, {}, options);

export const updateKnowledgeDocument = (
  id: string,
  body: KnowledgeDocumentUpdate,
  options?: ApiClientOptions,
) => authFetch<KnowledgeDocument>(`${BASE}/documents/${enc(id)}`, jsonBody("PATCH", body), options);

export const deleteKnowledgeDocument = (id: string, options?: ApiClientOptions) =>
  authFetch<KnowledgeDocument>(`${BASE}/documents/${enc(id)}`, { method: "DELETE" }, options);

export function uploadKnowledgeVersion(id: string, file: File, options?: ApiClientOptions) {
  const form = new FormData();
  form.append("file", file, file.name);
  return authFetch<KnowledgeDocument>(
    `${BASE}/documents/${enc(id)}/versions`,
    { method: "POST", body: form },
    options,
  );
}

export const reprocessKnowledgeDocument = (id: string, options?: ApiClientOptions) =>
  authFetch<KnowledgeDocument>(`${BASE}/documents/${enc(id)}/reprocess`, { method: "POST" }, options);

export const getKnowledgeStats = (options?: ApiClientOptions) =>
  authFetch<KnowledgeStats>(`${BASE}/stats`, {}, options);

export const searchKnowledge = (body: KnowledgeSearchRequest, options?: ApiClientOptions) =>
  authFetch<KnowledgeHit[]>(`${BASE}/search`, jsonBody("POST", body), options);
