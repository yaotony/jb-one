import type {
  Attachment,
  Conversation,
  ConversationStatus,
  CreateMessageRequest,
  Message,
  UpdateConversationRequest,
} from "@jb-one/shared-types";

import { authFetch, refreshAccessToken, type ApiClientOptions, type ApiResult } from "./api-client";
import { getAccessToken } from "./auth/session";
import { API_URL } from "./config";
import type { EventSourceFactory } from "./tasks-api";

/**
 * 上傳進度回呼：0～100。
 * `uploadFetch` 可替換上傳用的傳輸（測試用）；預設用 XMLHttpRequest，因為 fetch 拿不到上傳進度。
 */
export type ProgressHandler = (percent: number) => void;

export interface WorkspaceClientOptions extends ApiClientOptions {
  uploadFetch?: (onProgress: ProgressHandler) => typeof fetch;
  /** SSE 連線（測試注入假的 EventSource）；預設用瀏覽器的 EventSource */
  eventSource?: EventSourceFactory;
}

function jsonFetch<T>(path: string, init: RequestInit = {}, options: ApiClientOptions = {}) {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;

export const MESSAGE_PAGE_SIZE = 100;

export interface ListConversationsParams {
  status?: ConversationStatus;
  includeArchived?: boolean;
  page?: number;
  pageSize?: number;
}

export function listConversations(
  projectId: string,
  params: ListConversationsParams = {},
  options?: ApiClientOptions,
) {
  const query = new URLSearchParams();
  if (params.status) query.set("status", params.status);
  if (params.includeArchived) query.set("include_archived", "true");
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 100));
  return jsonFetch<Conversation[]>(`/api/v1/projects/${enc(projectId)}/conversations?${query}`, {}, options);
}

export function createConversation(projectId: string, title: string, options?: ApiClientOptions) {
  return jsonFetch<Conversation>(
    `/api/v1/projects/${enc(projectId)}/conversations`,
    { method: "POST", body: JSON.stringify({ title }) },
    options,
  );
}

export function updateConversation(id: string, body: UpdateConversationRequest, options?: ApiClientOptions) {
  return jsonFetch<Conversation>(
    `/api/v1/conversations/${enc(id)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    options,
  );
}

/** 訊息由舊到新；`meta.total` 用來算最後一頁。 */
export function listMessages(
  conversationId: string,
  params: { page?: number; pageSize?: number } = {},
  options?: ApiClientOptions,
) {
  const query = new URLSearchParams({
    page: String(params.page ?? 1),
    page_size: String(params.pageSize ?? MESSAGE_PAGE_SIZE),
  });
  return jsonFetch<Message[]>(`/api/v1/conversations/${enc(conversationId)}/messages?${query}`, {}, options);
}

export function sendMessage(conversationId: string, body: CreateMessageRequest, options?: ApiClientOptions) {
  return jsonFetch<Message>(
    `/api/v1/conversations/${enc(conversationId)}/messages`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

/** 用 XMLHttpRequest 實作 fetch 介面，只為了拿到上傳進度；回傳標準 Response 交給 apiFetch 解析。 */
export function xhrFetch(onProgress: ProgressHandler): typeof fetch {
  return ((input: RequestInfo | URL, init: RequestInit = {}) =>
    new Promise<Response>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open(init.method ?? "GET", String(input));
      const headers = new Headers(init.headers);
      headers.forEach((value, key) => xhr.setRequestHeader(key, value));
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(Math.round((event.loaded / event.total) * 100));
      };
      xhr.onload = () => {
        onProgress(100);
        resolve(
          new Response(xhr.responseText, {
            status: xhr.status,
            headers: { "Content-Type": xhr.getResponseHeader("Content-Type") ?? "application/json" },
          }),
        );
      };
      xhr.onerror = () => reject(new TypeError("上傳時連線中斷"));
      xhr.onabort = () => reject(new DOMException("已取消上傳", "AbortError"));
      init.signal?.addEventListener("abort", () => xhr.abort());
      xhr.send(init.body as XMLHttpRequestBodyInit | null);
    })) as typeof fetch;
}

/** 上傳附件（multipart，欄位 `file`）；Content-Type 交給瀏覽器帶 boundary。 */
export function uploadAttachment(
  projectId: string,
  file: File,
  {
    conversationId,
    onProgress = () => {},
    signal,
  }: { conversationId?: string | null; onProgress?: ProgressHandler; signal?: AbortSignal } = {},
  options: WorkspaceClientOptions = {},
): Promise<ApiResult<Attachment>> {
  const form = new FormData();
  form.append("file", file, file.name);
  if (conversationId) form.append("conversation_id", conversationId);
  const transport = options.uploadFetch?.(onProgress) ?? xhrFetch(onProgress);
  return authFetch<Attachment>(
    `/api/v1/projects/${enc(projectId)}/attachments`,
    { method: "POST", body: form, signal },
    { ...options, fetchImpl: transport },
  );
}

/**
 * 下載附件或縮圖：端點要 Bearer，不能直接放 `<a href>`／`<img src>`，
 * 所以先抓成 Blob 再交給畫面。401 時 refresh 一次再試。
 */
export async function fetchAttachmentBlob(
  attachmentId: string,
  kind: "file" | "thumbnail",
  options: ApiClientOptions = {},
): Promise<{ ok: true; blob: Blob } | { ok: false; status: number | null }> {
  const baseUrl = (options.baseUrl ?? API_URL).replace(/\/+$/, "");
  const doFetch = options.fetchImpl ?? fetch;
  const url = `${baseUrl}/api/v1/attachments/${enc(attachmentId)}${kind === "thumbnail" ? "/thumbnail" : ""}`;
  const send = () => {
    const token = getAccessToken();
    return doFetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {}, cache: "no-store" });
  };
  try {
    let response = await send();
    if (response.status === 401 && (await refreshAccessToken(options))) response = await send();
    if (!response.ok) return { ok: false, status: response.status };
    return { ok: true, blob: await response.blob() };
  } catch {
    return { ok: false, status: null };
  }
}
