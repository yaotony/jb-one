import type { ConnectionItem } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import IntegrationsPage from "@/app/automation/integrations/page";

import { fail, mockApi, ok } from "./admin-helpers";
import { makeProject } from "./project-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/automation/integrations" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const LIST = "GET /api/v1/integrations/connections";
const PROJECTS = "GET /api/v1/projects";

const projects = [
  makeProject({ id: "p-1", name: "請假系統" }),
  makeProject({ id: "p-2", name: "設備管理" }),
];
const projectsRoute = () => ok(projects, { page: 1, page_size: 100, total: projects.length });

const connection = (over: Partial<ConnectionItem> = {}): ConnectionItem => ({
  id: "c-1",
  name: "ERP API",
  type: "http",
  status: "active",
  config: {
    base_url: "https://erp.example.com/v1",
    auth_mode: "bearer",
    header_name: null,
    username: null,
    verify_tls: true,
  },
  credentials_set: true,
  credential_hint: "****1234",
  allowed_project_ids: ["p-1"],
  last_tested_at: null,
  last_test_ok: null,
  last_test_message: null,
  created_by: "u-1",
  updated_by: "u-1",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  ...over,
});

const list = (): ConnectionItem[] => [
  connection(),
  connection({
    id: "c-2",
    name: "公司郵件",
    type: "smtp",
    status: "disabled",
    config: { host: "smtp.example.com", port: 587, security: "starttls", username: "mailer", from_address: "no@x.co" },
    allowed_project_ids: [],
    last_tested_at: "2026-12-20T03:04:00Z",
    last_test_ok: false,
    last_test_message: "連得到伺服器，但登入被拒",
  }),
  connection({
    id: "c-3",
    name: "IT 通知",
    type: "teams_webhook",
    config: { channel_label: "IT" },
    credential_hint: "****abcd",
    allowed_project_ids: ["p-1", "p-2"],
    last_tested_at: "2026-12-21T03:04:00Z",
    last_test_ok: true,
    last_test_message: "測試訊息已送出（HTTP 200）",
  }),
];

const listRoute = (items: ConnectionItem[] = list()) => () => ok(items, { total: items.length });

describe("API 整合頁 /automation/integrations", () => {
  beforeEach(() => {
    permissions = ["integrations.manage"];
  });

  it("渲染列表：類型中文、狀態 Pill、允許 Project 數、最後測試與「尚未測試」", async () => {
    mockApi({ [LIST]: listRoute(), [PROJECTS]: projectsRoute });
    render(<IntegrationsPage />);

    expect(screen.getByRole("heading", { level: 1, name: "API 整合" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "外部連線清單" });
    for (const header of ["名稱", "類型", "狀態", "允許 Project", "最後測試", "操作"]) {
      expect(within(table).getByRole("columnheader", { name: header })).toBeInTheDocument();
    }
    const erp = screen.getByTestId("connection-ERP API");
    expect(erp).toHaveTextContent("HTTP API");
    expect(erp).toHaveTextContent("啟用中");
    expect(erp).toHaveTextContent("尚未測試");
    expect(erp).toHaveTextContent("憑證 ****1234");
    expect(within(erp).getAllByRole("cell")[3]).toHaveTextContent("1");

    const mail = screen.getByTestId("connection-公司郵件");
    expect(mail).toHaveTextContent("SMTP 郵件");
    expect(mail).toHaveTextContent("已停用");
    expect(mail).toHaveTextContent("失敗");
    expect(mail).not.toHaveTextContent("尚未測試");
    expect(within(mail).getByTitle("連得到伺服器，但登入被拒")).toBeInTheDocument();

    const teams = screen.getByTestId("connection-IT 通知");
    expect(teams).toHaveTextContent("Teams Webhook");
    expect(teams).toHaveTextContent("成功");
    expect(within(teams).getAllByRole("cell")[3]).toHaveTextContent("2");
  });

  it("沒有 integrations.manage：顯示無權限，也不呼叫任何 API", async () => {
    permissions = ["projects.read", "agents.read"];
    const { fn } = mockApi({});
    render(<IntegrationsPage />);
    expect(await screen.findByText("沒有權限管理 API 整合")).toBeInTheDocument();
    expect(fn).not.toHaveBeenCalled();
  });

  it("後端回 503 INTEGRATIONS_NOT_CONFIGURED：提示設定加密金鑰", async () => {
    mockApi({
      [LIST]: () => fail(503, "INTEGRATIONS_NOT_CONFIGURED", "尚未設定憑證加密金鑰"),
      [PROJECTS]: projectsRoute,
    });
    render(<IntegrationsPage />);
    expect(
      await screen.findByText(
        "尚未設定憑證加密金鑰，請 IT Admin 設定 INTEGRATIONS_ENCRYPTION_KEY 後重新啟動",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "新增連線" })).not.toBeInTheDocument();
  });

  it("其他載入失敗顯示錯誤", async () => {
    mockApi({ [LIST]: () => fail(500, "INTERNAL_ERROR", "伺服器錯誤"), [PROJECTS]: projectsRoute });
    render(<IntegrationsPage />);
    expect(await screen.findByText("無法載入連線")).toBeInTheDocument();
  });

  it("沒有任何連線時顯示空狀態", async () => {
    mockApi({ [LIST]: listRoute([]), [PROJECTS]: projectsRoute });
    render(<IntegrationsPage />);
    expect(await screen.findByText("沒有符合的連線")).toBeInTheDocument();
  });

  it("篩選：類型、狀態、Project 會帶進查詢參數", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({ [LIST]: listRoute(), [PROJECTS]: projectsRoute });
    render(<IntegrationsPage />);
    await screen.findByRole("table", { name: "外部連線清單" });
    await screen.findByRole("option", { name: "設備管理" });

    await user.selectOptions(screen.getByLabelText("類型"), "smtp");
    await user.selectOptions(screen.getByLabelText("狀態"), "disabled");
    await user.selectOptions(screen.getByLabelText("Project"), "p-2");
    await waitFor(() => {
      const last = calls.filter((c) => c.key === LIST).at(-1);
      expect(last?.url.searchParams.get("type")).toBe("smtp");
      expect(last?.url.searchParams.get("status")).toBe("disabled");
      expect(last?.url.searchParams.get("project_id")).toBe("p-2");
    });
  });

  describe("新增連線表單", () => {
    async function openCreate() {
      const user = userEvent.setup();
      const api = mockApi({
        [LIST]: listRoute(),
        [PROJECTS]: projectsRoute,
        "POST /api/v1/integrations/connections": () => ok(connection({ name: "新連線" }), {}, 201),
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "新增連線" }));
      return { user, panel: screen.getByRole("dialog"), ...api };
    }

    it("切換類型與認證方式時欄位跟著變：none 隱藏秘密、basic 出現使用者名稱、teams 只剩 Webhook URL", async () => {
      const { user, panel } = await openCreate();
      const q = within(panel);

      // http 預設：不需認證 → 沒有秘密欄位
      expect(q.getByLabelText("基底網址")).toBeInTheDocument();
      expect(q.queryByLabelText("API Key")).not.toBeInTheDocument();
      expect(q.queryByLabelText("Bearer Token")).not.toBeInTheDocument();
      expect(q.queryByLabelText("密碼")).not.toBeInTheDocument();
      expect(q.queryByLabelText("使用者名稱")).not.toBeInTheDocument();

      await user.selectOptions(q.getByLabelText("認證方式"), "api_key_header");
      expect(q.getByLabelText("Header 名稱")).toHaveValue("X-API-Key");
      expect(q.getByLabelText("API Key")).toHaveAttribute("type", "password");

      await user.selectOptions(q.getByLabelText("認證方式"), "bearer");
      expect(q.queryByLabelText("Header 名稱")).not.toBeInTheDocument();
      expect(q.getByLabelText("Bearer Token")).toBeInTheDocument();

      await user.selectOptions(q.getByLabelText("認證方式"), "basic");
      expect(q.getByLabelText("使用者名稱")).toBeInTheDocument();
      expect(q.getByLabelText("密碼")).toHaveAttribute("type", "password");

      await user.selectOptions(q.getByLabelText("認證方式"), "none");
      expect(q.queryByLabelText("密碼")).not.toBeInTheDocument();

      await user.selectOptions(q.getByLabelText("類型"), "teams_webhook");
      expect(q.queryByLabelText("基底網址")).not.toBeInTheDocument();
      expect(q.queryByLabelText("認證方式")).not.toBeInTheDocument();
      expect(q.getByLabelText("Webhook URL")).toHaveAttribute("type", "password");
      expect(q.getByLabelText("Webhook URL")).toHaveAttribute("autocomplete", "new-password");

      await user.selectOptions(q.getByLabelText("類型"), "smtp");
      expect(q.getByLabelText("主機")).toBeInTheDocument();
      expect(q.getByLabelText("埠")).toHaveValue(587);
      expect(q.queryByLabelText("密碼")).not.toBeInTheDocument(); // 沒有帳號就不需要密碼
      await user.type(q.getByLabelText("帳號"), "mailer");
      expect(q.getByLabelText("密碼")).toBeInTheDocument();

      await user.selectOptions(q.getByLabelText("類型"), "database");
      expect(q.getByLabelText("埠")).toHaveValue(5432);
      await user.selectOptions(q.getByLabelText("資料庫類型"), "mssql");
      expect(q.getByLabelText("埠")).toHaveValue(1433);
      expect(q.getByText(/MSSQL 連線測試尚未支援/)).toBeInTheDocument();
    });

    it("勾選允許的 Project，送出的 body 含 allowed_project_ids 與秘密", async () => {
      const { user, panel, calls } = await openCreate();
      const q = within(panel);
      expect(q.getByText(/未勾選任何 Project 時，沒有任何流程可以使用這條連線/)).toBeInTheDocument();
      await user.type(q.getByLabelText("名稱"), "新連線");
      await user.type(q.getByLabelText("基底網址"), "https://api.example.com");
      await user.selectOptions(q.getByLabelText("認證方式"), "bearer");
      await user.type(q.getByLabelText("Bearer Token"), "tok-secret-9999");
      await user.click(await q.findByRole("checkbox", { name: "設備管理" }));

      await user.click(q.getByRole("button", { name: "儲存" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      const post = calls.find((c) => c.method === "POST");
      expect(JSON.parse(post?.body ?? "{}")).toEqual({
        name: "新連線",
        type: "http",
        config: {
          base_url: "https://api.example.com",
          auth_mode: "bearer",
          header_name: null,
          username: null,
          verify_tls: true,
        },
        allowed_project_ids: ["p-2"],
        status: "active",
        secret: "tok-secret-9999",
      });
      expect(await screen.findByRole("status")).toHaveTextContent("已建立連線「新連線」");
    });

    it("過濾 Project 清單", async () => {
      const { user, panel } = await openCreate();
      const q = within(panel);
      await q.findByRole("checkbox", { name: "請假系統" });
      await user.type(q.getByLabelText("過濾 Project"), "設備");
      expect(q.queryByRole("checkbox", { name: "請假系統" })).not.toBeInTheDocument();
      expect(q.getByRole("checkbox", { name: "設備管理" })).toBeInTheDocument();
    });

    it("後端拒絕（422）時留在面板顯示訊息", async () => {
      const user = userEvent.setup();
      mockApi({
        [LIST]: listRoute(),
        [PROJECTS]: projectsRoute,
        "POST /api/v1/integrations/connections": () => fail(409, "CONFLICT", "已有同名的連線（名稱不分大小寫）"),
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "新增連線" }));
      const panel = screen.getByRole("dialog");
      await user.type(within(panel).getByLabelText("名稱"), "ERP API");
      await user.type(within(panel).getByLabelText("基底網址"), "https://api.example.com");
      await user.click(within(panel).getByRole("button", { name: "儲存" }));
      expect(await within(panel).findByRole("alert")).toHaveTextContent("已有同名的連線");
      expect(screen.getByRole("dialog")).toBeInTheDocument();
    });
  });

  describe("編輯連線", () => {
    it("秘密欄位只顯示 placeholder（末 4 碼）；沒填就不送 secret，只送有變的欄位", async () => {
      const user = userEvent.setup();
      let items = list();
      const { calls } = mockApi({
        [LIST]: () => ok(items, { total: items.length }),
        [PROJECTS]: projectsRoute,
        "PATCH /api/v1/integrations/connections/c-1": ({ body }) => {
          items = items.map((c) => (c.id === "c-1" ? { ...c, ...JSON.parse(body ?? "{}") } : c));
          return ok(items[0]);
        },
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "編輯 ERP API" }));
      const panel = screen.getByRole("dialog");
      const q = within(panel);

      const secret = q.getByLabelText("Bearer Token");
      expect(secret).toHaveValue("");
      expect(secret).toHaveAttribute("placeholder", "已設定（****1234），留空不變");
      expect(secret).not.toBeRequired();
      expect(q.getByLabelText("類型")).toBeDisabled();

      await user.selectOptions(q.getByLabelText("狀態"), "disabled");
      await user.click(q.getByRole("button", { name: "儲存" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      const patch = calls.find((c) => c.method === "PATCH");
      expect(JSON.parse(patch?.body ?? "{}")).toEqual({ status: "disabled" });
      expect(patch?.body).not.toContain("secret");
      expect(await screen.findByRole("status")).toHaveTextContent("已更新連線「ERP API」");
    });

    it("輸入新秘密才送 secret；改設定時整份 config 一起送", async () => {
      const user = userEvent.setup();
      const { calls } = mockApi({
        [LIST]: listRoute(),
        [PROJECTS]: projectsRoute,
        "PATCH /api/v1/integrations/connections/c-1": () => ok(connection()),
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "編輯 ERP API" }));
      const q = within(screen.getByRole("dialog"));
      await user.type(q.getByLabelText("Bearer Token"), "new-token-5678");
      await user.clear(q.getByLabelText("基底網址"));
      await user.type(q.getByLabelText("基底網址"), "https://erp2.example.com");
      await user.click(q.getByRole("button", { name: "儲存" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      expect(JSON.parse(calls.find((c) => c.method === "PATCH")?.body ?? "{}")).toEqual({
        config: {
          base_url: "https://erp2.example.com",
          auth_mode: "bearer",
          header_name: null,
          username: null,
          verify_tls: true,
        },
        secret: "new-token-5678",
      });
    });

    it("沒改任何欄位按儲存直接關閉，不送請求", async () => {
      const user = userEvent.setup();
      const { calls } = mockApi({ [LIST]: listRoute(), [PROJECTS]: projectsRoute });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "編輯 ERP API" }));
      await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "儲存" }));
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(calls.filter((c) => c.method !== "GET")).toHaveLength(0);
    });
  });

  describe("測試連線", () => {
    it("成功：頁面上方出現 status 橫幅，並重新載入", async () => {
      const user = userEvent.setup();
      const { calls } = mockApi({
        [LIST]: listRoute(),
        [PROJECTS]: projectsRoute,
        "POST /api/v1/integrations/connections/c-1/test": () =>
          ok({ ok: true, message: "連線成功（HTTP 204）", latency_ms: 12, tested_at: "2026-12-25T00:00:00Z" }),
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "測試連線 ERP API" }));
      const banner = await screen.findByRole("status");
      expect(banner).toHaveTextContent("「ERP API」測試成功：連線成功（HTTP 204）");
      await waitFor(() => expect(calls.filter((c) => c.key === LIST)).toHaveLength(2));
    });

    it("失敗（ok=false，HTTP 200）：出現 alert 橫幅含原因", async () => {
      const user = userEvent.setup();
      mockApi({
        [LIST]: listRoute(),
        [PROJECTS]: projectsRoute,
        "POST /api/v1/integrations/connections/c-1/test": () =>
          ok({ ok: false, message: "連得到伺服器，但認證被拒（HTTP 401），請確認憑證", latency_ms: 30, tested_at: "2026-12-25T00:00:00Z" }),
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "測試連線 ERP API" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("認證被拒");
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    it("API 本身失敗（例如 404）顯示後端訊息", async () => {
      const user = userEvent.setup();
      mockApi({
        [LIST]: listRoute(),
        [PROJECTS]: projectsRoute,
        "POST /api/v1/integrations/connections/c-1/test": () => fail(404, "NOT_FOUND", "找不到請求的資源"),
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "測試連線 ERP API" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("找不到請求的資源");
    });
  });

  describe("刪除", () => {
    it("先出現頁面內確認，確認前不送請求；取消後不刪", async () => {
      const user = userEvent.setup();
      const { calls } = mockApi({ [LIST]: listRoute(), [PROJECTS]: projectsRoute });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "刪除 ERP API" }));
      const confirm = screen.getByRole("alertdialog");
      expect(confirm).toHaveTextContent("刪除後憑證一併銷毀、無法復原");
      expect(calls.some((c) => c.method === "DELETE")).toBe(false);
      await user.click(within(confirm).getByRole("button", { name: "取消" }));
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
      expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    });

    it("確認後呼叫 DELETE 並重新載入", async () => {
      const user = userEvent.setup();
      let items = list();
      const { calls } = mockApi({
        [LIST]: () => ok(items, { total: items.length }),
        [PROJECTS]: projectsRoute,
        "DELETE /api/v1/integrations/connections/c-1": () => {
          items = items.filter((c) => c.id !== "c-1");
          return ok({ message: "連線已刪除" });
        },
      });
      render(<IntegrationsPage />);
      await user.click(await screen.findByRole("button", { name: "刪除 ERP API" }));
      await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確定刪除" }));
      expect(await screen.findByRole("status")).toHaveTextContent("已刪除連線「ERP API」");
      await waitFor(() => expect(screen.queryByTestId("connection-ERP API")).not.toBeInTheDocument());
      expect(calls.some((c) => c.key === "DELETE /api/v1/integrations/connections/c-1")).toBe(true);
    });
  });
});
