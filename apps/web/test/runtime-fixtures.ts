import type {
  RuntimeApprovalInstance,
  RuntimeApprovalView,
  RuntimeEntity,
  RuntimeHistoryEntry,
  RuntimeManifest,
  RuntimeRecord,
  RuntimeStateRef,
} from "@jb-one/shared-types";
import { vi } from "vitest";

import { apiOk, jsonResponse } from "@/test/helpers";

export const APP = "it_request";
/** 正式環境（元件預設的環境）與測試環境的 runtime 路徑。 */
export const RT = `/runtime/prod/apps/${APP}`;
export const RT_TEST = `/runtime/test/apps/${APP}`;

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
  environment: "production",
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
    transition: null,
    step: null,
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
    transition: null,
    step: null,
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

// ---- 簽核（#84），格式依 docs/API_SPEC.md ----

export const stateRef = (code: string, name: string, extra: Partial<RuntimeStateRef> = {}): RuntimeStateRef => ({
  code,
  name,
  editable: false,
  final: false,
  ...extra,
});

/** 沒有任何簽核單、也沒有可做的動作。 */
export const emptyApprovals: RuntimeApprovalView = {
  record_id: "r-1",
  entity: "work_request",
  state: stateRef("draft", "草稿", { editable: true }),
  transitions: [],
  approval_actions: [],
  current_instance_id: null,
  instances: [],
};

/** 一張被退回、一張進行中（三關：主管已核准、條件跳過、資訊中心待簽，其中一關有已停用的核准人）。 */
export const rejectedInstance: RuntimeApprovalInstance = {
  id: "inst-1",
  transition: { code: "submit", name: "送出需求" },
  status: "rejected",
  from_state: stateRef("draft", "草稿", { editable: true }),
  target_state: stateRef("closed", "已結案", { final: true }),
  reject_to: stateRef("draft", "草稿", { editable: true }),
  requested_by: { id: "u-1", name: "lee", active: true },
  created_at: "2026-12-25T01:00:00+00:00",
  completed_at: "2026-12-25T02:00:00+00:00",
  current_step: null,
  steps: [
    {
      code: "manager",
      name: "部門主管核准",
      state: "pending_manager",
      seq: 0,
      mode: "any",
      status: "rejected",
      skipped_reason: null,
      activated_at: "2026-12-25T01:00:00+00:00",
      groups: [
        {
          index: 0,
          type: "department_manager",
          status: "rejected",
          approvers: [
            {
              user: { id: "u-9", name: "陳主管", active: true },
              status: "rejected",
              comment: "工時估太少",
              acted_at: "2026-12-25T02:00:00+00:00",
            },
          ],
        },
      ],
    },
  ],
};

export const activeInstance: RuntimeApprovalInstance = {
  id: "inst-2",
  transition: { code: "submit", name: "送出需求" },
  status: "in_progress",
  from_state: stateRef("draft", "草稿", { editable: true }),
  target_state: stateRef("closed", "已結案", { final: true }),
  reject_to: stateRef("draft", "草稿", { editable: true }),
  requested_by: { id: "u-1", name: "lee", active: true },
  created_at: "2026-12-26T01:00:00+00:00",
  completed_at: null,
  current_step: "it_center",
  steps: [
    {
      code: "manager",
      name: "部門主管核准",
      state: "pending_manager",
      seq: 0,
      mode: "any",
      status: "approved",
      skipped_reason: null,
      activated_at: "2026-12-26T01:00:00+00:00",
      groups: [
        {
          index: 0,
          type: "department_manager",
          status: "approved",
          approvers: [
            {
              user: { id: "u-9", name: "陳主管", active: true },
              status: "approved",
              comment: "同意",
              acted_at: "2026-12-26T02:00:00+00:00",
            },
          ],
        },
      ],
    },
    {
      code: "director",
      name: "高階主管核准",
      state: "pending_director",
      seq: 1,
      mode: "all",
      status: "skipped",
      skipped_reason: "condition",
      activated_at: null,
      groups: [],
    },
    {
      code: "it_center",
      name: "資訊中心審核",
      state: "pending_it",
      seq: 2,
      mode: "all",
      status: "pending",
      skipped_reason: null,
      activated_at: "2026-12-26T02:00:00+00:00",
      groups: [
        {
          index: 0,
          type: "role",
          status: "pending",
          approvers: [
            { user: { id: "u-5", name: "林資訊", active: true }, status: "pending", comment: null, acted_at: null },
            { user: { id: "u-6", name: "張離職", active: false }, status: "pending", comment: null, acted_at: null },
          ],
        },
      ],
    },
  ],
};

export const approvalChainView: RuntimeApprovalView = {
  record_id: "r-1",
  entity: "work_request",
  state: stateRef("pending_it", "待資訊中心審核"),
  transitions: [],
  approval_actions: [],
  current_instance_id: "inst-2",
  instances: [activeInstance, rejectedInstance],
};
