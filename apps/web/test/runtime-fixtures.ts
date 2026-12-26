import type { RuntimeEntity, RuntimeHistoryEntry, RuntimeManifest, RuntimeRecord } from "@jb-one/shared-types";
import { vi } from "vitest";

import { apiOk, jsonResponse } from "@/test/helpers";

export const APP = "it_request";
export const RT = `/runtime/apps/${APP}`;

const workRequest: RuntimeEntity = {
  code: "work_request",
  name: "需求單",
  title_field: "title",
  soft_delete: true,
  fields: [
    { code: "title", name: "需求標題", type: "string", required: true, max_length: 200 },
    {
      code: "category",
      name: "需求分類",
      type: "enum",
      required: true,
      options: [
        { value: "system_dev", label: "新系統開發" },
        { value: "report", label: "報表需求" },
      ],
    },
    {
      code: "priority",
      name: "優先級",
      type: "enum",
      default: { literal: "normal" },
      options: [
        { value: "normal", label: "普通" },
        { value: "high", label: "高" },
      ],
    },
    { code: "description", name: "需求說明", type: "text", max_length: 4000 },
    { code: "expected_date", name: "期望完成日", type: "date" },
    { code: "estimated_hours", name: "預估工時", type: "decimal", scale: 1, required: true },
    { code: "assignee", name: "處理人員", type: "user" },
    { code: "progress", name: "進度（%）", type: "integer", default: { literal: 0 } },
    { code: "closed_at", name: "結案時間", type: "datetime" },
    { code: "asset", name: "相關資產", type: "reference", entity: "asset" },
    { code: "vault_ref", name: "保管項目", type: "reference", entity: "vault" },
    { code: "requester_dept", name: "需求部門", type: "department" },
    { code: "urgent", name: "急件", type: "boolean" },
    { code: "owner", name: "負責人", type: "user", default: { from: "current_user" } },
  ],
  system_fields: [],
  actions: ["create", "read", "update", "delete"],
  scope: "own",
  states: [
    { code: "draft", name: "草稿", editable: true },
    { code: "pending_manager", name: "待主管核准" },
    { code: "closed", name: "已結案", final: true },
  ],
  transitions: [],
  initial_state: "draft",
};

const asset: RuntimeEntity = {
  code: "asset",
  name: "資產",
  title_field: "name",
  soft_delete: true,
  fields: [{ code: "name", name: "名稱", type: "string", required: true }],
  system_fields: [],
  actions: ["read"],
  scope: "all",
  states: [],
  transitions: [],
  initial_state: null,
};

const vault: RuntimeEntity = { ...asset, code: "vault", name: "保管", actions: [], scope: null };

export const manifest: RuntimeManifest = {
  app: { code: APP, name: "IT 需求單", description: null },
  environment: "test",
  version: { id: "v-2", version: 2, dsl_version: "1.0" },
  user: {
    id: "u-1",
    name: "王小明",
    department: { id: "d-1", name: "資訊部" },
    roles: [{ code: "applicant", name: "申請人" }],
  },
  menu: [{ type: "page", name: "需求單", page: "request_list" }],
  pages: [
    {
      code: "request_list",
      type: "list",
      title: "需求單列表",
      entity: "work_request",
      columns: ["title", "category", "state", "estimated_hours", "expected_date", "assignee", "progress", "created_at"],
      filters: ["category", "state", "assignee", "expected_date"],
      search_fields: ["title"],
      default_sort: { field: "created_at", direction: "desc" },
      page_size: 20,
    },
    {
      code: "request_form",
      type: "form",
      title: "提出需求",
      entity: "work_request",
      sections: [
        { title: "基本資料", fields: ["title", "category", "priority", "expected_date", "urgent"] },
        {
          title: "需求內容",
          fields: ["description", "estimated_hours", "assignee", "owner", "asset", "requester_dept", "closed_at"],
        },
      ],
    },
    {
      code: "request_detail",
      type: "detail",
      title: "需求單明細",
      entity: "work_request",
      sections: [
        { title: "基本資料", fields: ["title", "category", "state", "created_by", "created_department_id", "created_at"] },
        { title: "需求內容", fields: ["estimated_hours", "expected_date", "assignee", "asset", "urgent", "closed_at"] },
      ],
      show_history: true,
    },
  ],
  entities: [workRequest, asset, vault],
  dashboards: [],
};

export function makeRecord(overrides: Partial<RuntimeRecord> & { values?: RuntimeRecord["values"] } = {}): RuntimeRecord {
  const { values, ...rest } = overrides;
  return {
    id: "r-1",
    values: {
      title: "申請新電腦",
      category: "system_dev",
      priority: "normal",
      state: "draft",
      estimated_hours: "12.5",
      expected_date: "2027-01-10",
      assignee: "u-2",
      progress: 30,
      closed_at: null,
      asset: null,
      urgent: false,
      created_by: "u-1",
      created_department_id: "d-1",
      created_at: "2026-12-26T03:00:00+00:00",
      updated_at: "2026-12-26T03:00:00+00:00",
      ...values,
    },
    display: { assignee: "wang", created_by: "lee", created_department_id: "資訊部", asset: null },
    actions: ["update", "delete"],
    ...rest,
  };
}

export const historyFixture: RuntimeHistoryEntry[] = [
  {
    id: 1,
    action: "create",
    actor: { id: "u-1", name: "lee" },
    from_state: null,
    to_state: "draft",
    changes: [{ field: "title", from: null, to: "申請新電腦", from_display: null, to_display: null }],
    comment: null,
    created_at: "2026-12-26T03:00:00+00:00",
  },
  {
    id: 2,
    action: "update",
    actor: null,
    from_state: "draft",
    to_state: "draft",
    changes: [
      { field: "assignee", from: "u-2", to: "u-3", from_display: "wang", to_display: "chen" },
      { field: "estimated_hours", from: "8", to: "12.5", from_display: null, to_display: null },
    ],
    comment: null,
    created_at: "2026-12-26T06:30:00+00:00",
  },
];

type Handler = (url: URL, init: RequestInit) => Response | Promise<Response>;

/** 依 `METHOD /path` 分派的 fetch mock；沒有對應的路由回 404。 */
export function routedFetch(routes: Record<string, Handler>) {
  return vi.fn(async (input: string, init: RequestInit = {}) => {
    const url = new URL(input);
    const key = `${init.method ?? "GET"} ${url.pathname}`;
    const handler = routes[key];
    if (!handler) {
      return jsonResponse({ success: false, error: { code: "NOT_FOUND", message: `no route ${key}`, details: [] } }, 404);
    }
    return handler(url, init);
  }) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
}

export function listResponse(items: RuntimeRecord[], meta: { page?: number; page_size?: number; total?: number } = {}) {
  return jsonResponse({
    success: true,
    data: items,
    meta: { page: 1, page_size: 20, total: items.length, ...meta },
  });
}

export const ok = (data: unknown, status = 200) => jsonResponse(apiOk(data), status);

export function requestsTo(fetchImpl: ReturnType<typeof vi.fn>, method: string, pathSuffix: string) {
  return fetchImpl.mock.calls
    .map(([url, init]) => ({ url: new URL(url as string), init: (init ?? {}) as RequestInit }))
    .filter(({ url, init }) => (init.method ?? "GET") === method && url.pathname.endsWith(pathSuffix));
}
