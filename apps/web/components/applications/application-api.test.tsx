import type { ApiCall, ApiKey, ApiPermissionsData, OpenApiDocument } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ApiResult } from "@/lib/api-client";
import * as api from "@/lib/api-keys-api";
import { RUNTIME_URL } from "@/lib/config";
import { makeApplication } from "@/test/application-fixtures";

import { ApplicationApi } from "./application-api";

vi.mock("@/lib/api-keys-api");
const mocked = vi.mocked(api);

const okR = <T,>(data: T, meta: Record<string, unknown> = {}): ApiResult<T> => ({ ok: true, status: 200, data, meta });
const failR = (status: number, code: string, message: string, details: unknown[] = []): ApiResult<never> => ({
  ok: false,
  kind: "http",
  status,
  error: { code, message, details },
});

const DOC: OpenApiDocument = {
  openapi: "3.1.0",
  info: { title: "IT 需求單 API", version: "2" },
  servers: [{ url: "/runtime/test/apps/it_request" }],
  tags: [{ name: "work_request", description: "工作需求" }],
  paths: {
    "/entities/work_request/records": {
      get: {
        tags: ["work_request"],
        summary: "列出工作需求",
        operationId: "list_work_request",
        "x-jb-permission": "work_request:read",
        parameters: [{ name: "page", in: "query", description: "頁碼", schema: { type: "integer" } }],
        responses: { "200": {} },
      },
      post: {
        tags: ["work_request"],
        summary: "新增工作需求",
        operationId: "create_work_request",
        "x-jb-permission": "work_request:create",
        requestBody: { content: { "application/json": { schema: { $ref: "#/components/schemas/work_requestCreate" } } } },
        responses: { "201": {}, "422": {} },
      },
    },
    "/entities/work_request/records/{record_id}": {
      parameters: [{ name: "record_id", in: "path", description: "紀錄編號", schema: { type: "string" } }],
      delete: {
        tags: ["work_request"],
        summary: "刪除工作需求",
        operationId: "delete_work_request",
        "x-jb-permission": "work_request:delete",
        responses: { "200": {} },
      },
    },
  },
  components: {
    schemas: {
      work_requestCreate: {
        type: "object",
        required: ["title"],
        properties: {
          title: { type: "string", description: "標題", maxLength: 80 },
          priority: { type: ["string", "null"], description: "優先序", enum: ["low", "high"] },
        },
      },
    },
  },
};

const PERMISSIONS: ApiPermissionsData = {
  environment: "test",
  version: 2,
  options: (["read", "create", "update", "delete"] as const).map((action) => ({
    code: `work_request:${action}`,
    entity: "work_request",
    entity_name: "工作需求",
    action,
  })),
};

const key = (over: Partial<ApiKey> = {}): ApiKey => ({
  id: "k-1",
  application_id: "a-1",
  environment: "test",
  name: "ERP 串接",
  key_prefix: "jbk_test_AbCd1234",
  permissions: ["work_request:read"],
  rate_limit_per_minute: 60,
  expires_at: "2027-03-01T00:00:00Z",
  status: "active",
  created_at: "2026-12-20T03:00:00Z",
  created_by: { id: "u-1", employee_no: "E001", username: "alice" },
  revoked_at: null,
  revoked_by: null,
  last_used_at: null,
  ...over,
});

const call = (over: Partial<ApiCall> = {}): ApiCall => ({
  id: "c-1",
  key: { id: "k-1", name: "ERP 串接", key_prefix: "jbk_test_AbCd1234" },
  environment: "test",
  occurred_at: "2026-12-26T03:00:00Z",
  method: "GET",
  path: "/entities/work_request/records",
  status: 200,
  duration_ms: 12,
  source_ip: "10.0.0.5",
  request_id: "req-abc",
  ...over,
});

beforeEach(() => {
  vi.resetAllMocks();
  mocked.getOpenApiDocument.mockResolvedValue(okR(DOC));
  mocked.listApiKeys.mockResolvedValue(okR([key()]));
  mocked.getApiPermissions.mockResolvedValue(okR(PERMISSIONS));
  mocked.listApiCalls.mockResolvedValue(okR([call()], { page: 1, page_size: 20, total: 1 }));
});

describe("應用 API 分頁", () => {
  it("顯示操作、Base URL 與 curl 範例（含完整網址與認證標頭）", async () => {
    render(<ApplicationApi application={makeApplication()} />);
    // Base URL 用 runtime 的位址，不是 web 自己的 origin（#162）
    const base = `${RUNTIME_URL}/runtime/test/apps/it_request`;
    expect(RUNTIME_URL).not.toBe(window.location.origin);
    expect(await screen.findByText("IT 需求單 API")).toBeInTheDocument();
    expect(screen.getByText(base)).toBeInTheDocument();
    const docs = within(screen.getByRole("region", { name: "API 文件與呼叫範例" }));
    expect(docs.getAllByText("/entities/work_request/records").length).toBeGreaterThan(0);
    expect(docs.getByText("work_request:read")).toBeInTheDocument();
    expect(docs.getByText("work_request:create")).toBeInTheDocument();
    expect(docs.getByText("POST")).toBeInTheDocument();
    // 欄位表：解析 $ref
    expect(docs.getByRole("table", { name: "POST /entities/work_request/records 請求內容" })).toHaveTextContent("標題");

    const examples = within(docs.getByRole("group", { name: "呼叫範例" }));
    const texts = examples.getAllByText(/curl/).map((node) => node.textContent ?? "");
    expect(texts[0]).toContain('Authorization: Bearer <你的 API 金鑰>');
    expect(texts[0]).toContain(`${base}/entities/work_request/records`);
    expect(texts[1]).toContain("-X POST");
    expect(texts[1]).toContain(`'{"title":"範例文字"}'`);
  });

  it("環境未部署（404 APP_NOT_DEPLOYED）顯示 EmptyState", async () => {
    mocked.getOpenApiDocument.mockResolvedValue(failR(404, "APP_NOT_DEPLOYED", "尚未部署"));
    render(<ApplicationApi application={makeApplication()} />);
    expect(await screen.findByText("這個環境還沒有部署，部署後才有 API 文件")).toBeInTheDocument();
  });

  it("尚未發布時正式環境選項停用", async () => {
    render(<ApplicationApi application={makeApplication({ current_version_id: null })} />);
    expect(screen.getByRole("button", { name: "正式環境" })).toBeDisabled();
    expect(screen.getByText("正式環境尚未發布")).toBeInTheDocument();
    await screen.findByText("IT 需求單 API");
  });

  it("can_manage=false：沒有金鑰表與建立按鈕，也不呼叫金鑰、呼叫紀錄、權限碼 API", async () => {
    render(<ApplicationApi application={makeApplication({ can_manage: false })} />);
    await screen.findByText("IT 需求單 API");
    expect(screen.getByText("只有專案 owner 或應用管理者可以建立與管理 API 金鑰。")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "API 金鑰" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "建立金鑰" })).not.toBeInTheDocument();
    expect(mocked.listApiKeys).not.toHaveBeenCalled();
    expect(mocked.listApiCalls).not.toHaveBeenCalled();
    expect(mocked.getApiPermissions).not.toHaveBeenCalled();
  });

  it("建立流程：勾修改自動勾讀取；送出 body 正確；一次性明文；關閉後清掉並重新載入", async () => {
    const user = userEvent.setup();
    const created = key({ id: "k-2", name: "新金鑰" });
    mocked.createApiKey.mockResolvedValue(okR({ key: created, secret: "jbk_test_SECRET_VALUE_xyz" }));
    render(<ApplicationApi application={makeApplication()} />);
    await screen.findByRole("table", { name: "API 金鑰" });
    expect(mocked.listApiKeys).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "建立金鑰" }));
    const form = within(await screen.findByRole("group", { name: "建立 API 金鑰" }));
    await user.type(form.getByLabelText("名稱"), "新金鑰");
    const read = await form.findByRole("checkbox", { name: "工作需求 讀取" });
    await user.click(form.getByRole("checkbox", { name: "工作需求 修改" }));
    expect(read).toBeChecked();
    expect(read).toBeDisabled();

    await user.click(form.getByRole("button", { name: "建立" }));

    await waitFor(() => expect(mocked.createApiKey).toHaveBeenCalledTimes(1));
    const [appId, body] = mocked.createApiKey.mock.calls[0]!;
    expect(appId).toBe("a-1");
    expect(body).toMatchObject({
      environment: "test",
      name: "新金鑰",
      permissions: ["work_request:read", "work_request:update"],
      rate_limit_per_minute: 60,
    });
    const days = (new Date(body.expires_at as string).getTime() - Date.now()) / 86_400_000;
    expect(days).toBeGreaterThan(89.9);
    expect(days).toBeLessThan(90.1);

    const reveal = await screen.findByRole("group", { name: "新建立的 API 金鑰" });
    expect(within(reveal).getByDisplayValue("jbk_test_SECRET_VALUE_xyz")).toHaveAttribute("readonly");
    expect(reveal).toHaveTextContent("這是唯一一次顯示完整金鑰");

    await user.click(within(reveal).getByRole("button", { name: "我已保存，關閉" }));
    expect(screen.queryByDisplayValue("jbk_test_SECRET_VALUE_xyz")).not.toBeInTheDocument();
    await waitFor(() => expect(mocked.listApiKeys).toHaveBeenCalledTimes(2));
  });

  it("選「不過期」顯示風險提醒，送出 expires_at 為 null", async () => {
    const user = userEvent.setup();
    mocked.createApiKey.mockResolvedValue(okR({ key: key(), secret: "s" }));
    render(<ApplicationApi application={makeApplication()} />);
    await user.click(await screen.findByRole("button", { name: "建立金鑰" }));
    const form = within(await screen.findByRole("group", { name: "建立 API 金鑰" }));
    await user.type(form.getByLabelText("名稱"), "長期");
    await user.click(await form.findByRole("checkbox", { name: "工作需求 讀取" }));
    await user.selectOptions(form.getByLabelText("有效期限"), "never");
    expect(form.getByText(/建議設定期限並定期輪替/)).toBeInTheDocument();
    await user.click(form.getByRole("button", { name: "建立" }));
    await waitFor(() => expect(mocked.createApiKey).toHaveBeenCalled());
    expect(mocked.createApiKey.mock.calls[0]![1].expires_at).toBeNull();
  });

  it("422 錯誤列出 details 訊息", async () => {
    const user = userEvent.setup();
    mocked.createApiKey.mockResolvedValue(
      failR(422, "VALIDATION_ERROR", "輸入不正確", [{ field: "permissions[0]", code: "invalid", message: "權限碼不存在" }]),
    );
    render(<ApplicationApi application={makeApplication()} />);
    await user.click(await screen.findByRole("button", { name: "建立金鑰" }));
    const form = within(await screen.findByRole("group", { name: "建立 API 金鑰" }));
    await user.type(form.getByLabelText("名稱"), "x");
    await user.click(await form.findByRole("checkbox", { name: "工作需求 讀取" }));
    await user.click(form.getByRole("button", { name: "建立" }));
    expect(await form.findByText("輸入不正確")).toBeInTheDocument();
    expect(form.getByText("permissions[0]：權限碼不存在")).toBeInTheDocument();
  });

  it("環境未部署（權限碼為空）時說明不能建立", async () => {
    const user = userEvent.setup();
    mocked.getApiPermissions.mockResolvedValue(okR({ environment: "test", version: null, options: [] }));
    render(<ApplicationApi application={makeApplication()} />);
    await user.click(await screen.findByRole("button", { name: "建立金鑰" }));
    expect(await screen.findByText("這個環境尚未部署，不能建立 API 金鑰。")).toBeInTheDocument();
  });

  it("撤銷流程：撤銷、確認後呼叫 revokeApiKey；已撤銷的列沒有撤銷按鈕", async () => {
    const user = userEvent.setup();
    mocked.listApiKeys.mockResolvedValue(okR([key(), key({ id: "k-3", name: "舊的", status: "revoked" })]));
    mocked.revokeApiKey.mockResolvedValue(okR(key({ status: "revoked" })));
    render(<ApplicationApi application={makeApplication()} />);
    await screen.findByRole("table", { name: "API 金鑰" });
    expect(screen.getAllByRole("button", { name: /^撤銷 / })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "撤銷 舊的" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "撤銷 ERP 串接" }));
    const confirm = within(screen.getByRole("group", { name: "確認撤銷 ERP 串接" }));
    expect(confirm.getByText(/確定要撤銷「ERP 串接」/)).toBeInTheDocument();
    await user.click(confirm.getByRole("button", { name: "確認撤銷" }));

    await waitFor(() => expect(mocked.revokeApiKey).toHaveBeenCalledWith("a-1", "k-1"));
    await waitFor(() => expect(mocked.listApiKeys).toHaveBeenCalledTimes(2));
  });

  it("呼叫紀錄：渲染列；切到 4xx 帶 statusClass；切到正式環境以 production 重新載入", async () => {
    const user = userEvent.setup();
    render(<ApplicationApi application={makeApplication({ current_version_id: "v-1" })} />);
    const table = await screen.findByRole("table", { name: "呼叫紀錄" });
    expect(table).toHaveTextContent("req-abc");
    expect(table).toHaveTextContent("10.0.0.5");
    expect(screen.getByText(/共/)).toHaveTextContent("共 1 筆");
    expect(mocked.listApiCalls).toHaveBeenLastCalledWith(
      "a-1",
      expect.objectContaining({ environment: "test", page: 1, pageSize: 20 }),
    );

    await user.selectOptions(screen.getByLabelText("狀態"), "4xx");
    await waitFor(() =>
      expect(mocked.listApiCalls).toHaveBeenLastCalledWith("a-1", expect.objectContaining({ statusClass: "4xx" })),
    );

    await user.click(screen.getByRole("button", { name: "正式環境" }));
    await waitFor(() =>
      expect(mocked.listApiCalls).toHaveBeenLastCalledWith("a-1", expect.objectContaining({ environment: "production" })),
    );
    expect(mocked.getOpenApiDocument).toHaveBeenLastCalledWith("a-1", "production");
  });

  it("沒有呼叫紀錄時顯示 EmptyState", async () => {
    mocked.listApiCalls.mockResolvedValue(okR([], { page: 1, page_size: 20, total: 0 }));
    render(<ApplicationApi application={makeApplication()} />);
    expect(await screen.findByText("還沒有呼叫紀錄")).toBeInTheDocument();
  });
});
