import type { AppSecretsData } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeApplication } from "@/test/application-fixtures";

import { ApplicationCenter } from "./application-center";
import { ApplicationSecrets } from "./application-secrets";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/application" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const initial = (environment: AppSecretsData["environment"] = "test"): AppSecretsData => ({
  environment,
  items: [
    {
      name: "SMTP_PASSWORD",
      required_by: ["leave_api"],
      is_set: true,
      updated_at: "2026-12-20T03:00:00Z",
      updated_by: { id: "u-9", employee_no: "E009", username: "itadmin" },
    },
    { name: "LDAP_BIND_PASSWORD", required_by: ["leave_api", "report_api"], is_set: false, updated_at: null, updated_by: null },
  ],
  missing: ["LDAP_BIND_PASSWORD"],
  can_edit: true,
});

const SECRET_VALUE = "super-secret-value-123";

const SECRETS = "/api/v1/applications/a-1/secrets";

/** 兩個環境各回自己的資料；依 `?environment=` 分流。 */
function secretsRoutes(
  data: Partial<Record<"test" | "production", AppSecretsData>> = {},
  put?: (environment: string, body: string | null) => Response,
) {
  return {
    [`GET ${SECRETS}`]: ({ url }: { url: URL }) => {
      const environment = (url.searchParams.get("environment") ?? "test") as "test" | "production";
      return ok(data[environment] ?? initial(environment));
    },
    ...(put
      ? { [`PUT ${SECRETS}`]: ({ url, body }: { url: URL; body: string | null }) => put(url.searchParams.get("environment") ?? "test", body) }
      : {}),
  };
}

const panel = (environment: "test" | "production") =>
  within(screen.getByRole("region", { name: environment === "test" ? "測試環境憑證" : "正式環境憑證" }));

describe("應用憑證設定", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    permissions = ["app_secrets.manage"];
  });

  it("沒有 app_secrets.manage：只顯示沒有權限，完全不呼叫 secrets API", async () => {
    permissions = ["applications.manage"];
    const api = mockApi({});
    render(<ApplicationSecrets applicationId="a-1" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("你沒有權限查看應用憑證");
    expect(api.calls).toHaveLength(0);
    expect(screen.queryByRole("table", { name: /應用憑證/ })).not.toBeInTheDocument();
  });

  it("分「測試環境」「正式環境」兩欄，各自載入（environment=test／production）；說明正式憑證只注入正式環境", async () => {
    const api = mockApi(secretsRoutes());
    render(<ApplicationSecrets applicationId="a-1" />);

    expect(await screen.findByRole("table", { name: "測試環境應用憑證" })).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: "正式環境應用憑證" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "測試環境" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "正式環境" })).toBeInTheDocument();
    expect(screen.getByText(/正式環境的憑證只注入正式環境的服務/)).toBeInTheDocument();
    expect(api.calls.map((c) => c.url.searchParams.get("environment")).sort()).toEqual(["production", "test"]);
  });

  it("兩欄各自顯示自己的狀態：一欄已補齊、另一欄還缺", async () => {
    mockApi(
      secretsRoutes({
        test: { ...initial("test"), missing: [], items: initial("test").items.map((item) => ({ ...item, is_set: true })) },
        production: initial("production"),
      }),
    );
    render(<ApplicationSecrets applicationId="a-1" />);
    await screen.findByRole("table", { name: "正式環境應用憑證" });
    await screen.findByRole("table", { name: "測試環境應用憑證" });
    expect(panel("production").getByLabelText("正式環境缺少的憑證")).toHaveTextContent("還缺 1 個憑證：LDAP_BIND_PASSWORD");
    expect(panel("test").queryByLabelText("測試環境缺少的憑證")).not.toBeInTheDocument();
  });

  it("列出名稱、使用的服務與是否已設定，並提示缺少的憑證；不顯示任何值", async () => {
    mockApi(secretsRoutes());
    render(<ApplicationSecrets applicationId="a-1" />);

    const table = await screen.findByRole("table", { name: "測試環境應用憑證" });
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("SMTP_PASSWORD");
    expect(rows[1]).toHaveTextContent("leave_api");
    expect(rows[1]).toHaveTextContent("已設定");
    expect(rows[1]).toHaveTextContent("itadmin");
    expect(rows[2]).toHaveTextContent("LDAP_BIND_PASSWORD");
    expect(rows[2]).toHaveTextContent("leave_api、report_api");
    expect(rows[2]).toHaveTextContent("尚未設定");
    expect(screen.getByLabelText("測試環境缺少的憑證")).toHaveTextContent("還缺 1 個憑證：LDAP_BIND_PASSWORD");
    for (const input of within(table).getAllByLabelText(/的新值/)) {
      expect(input).toHaveAttribute("type", "password");
      expect(input).toHaveValue("");
    }
  });

  it("在正式欄輸入後送出：PUT 帶 environment=production，只更新正式欄，測試欄不受影響；畫面不出現明文", async () => {
    const api = mockApi(
      secretsRoutes({}, (environment) =>
        ok({
          ...initial(environment as "test" | "production"),
          items: initial().items.map((item) =>
            item.name === "LDAP_BIND_PASSWORD"
              ? { ...item, is_set: true, updated_at: "2026-12-26T08:00:00Z", updated_by: { id: "u-9", employee_no: "E009", username: "itadmin" } }
              : item,
          ),
          missing: [],
        }),
      ),
    );
    const u = userEvent.setup();
    render(<ApplicationSecrets applicationId="a-1" />);
    await screen.findByRole("table", { name: "測試環境應用憑證" });
    await screen.findByRole("table", { name: "正式環境應用憑證" });
    const input = panel("production").getByLabelText("LDAP_BIND_PASSWORD 的新值");

    await u.type(input, SECRET_VALUE);
    expect(input).toHaveAttribute("type", "password");
    await u.click(within(input.closest("tr")!).getByRole("button", { name: "設定" }));

    const put = api.calls.find((c) => c.method === "PUT")!;
    expect(put.url.searchParams.get("environment")).toBe("production");
    expect(JSON.parse(put.body!)).toEqual({ secrets: { LDAP_BIND_PASSWORD: SECRET_VALUE } });
    expect(api.calls.filter((c) => c.method === "PUT")).toHaveLength(1);

    await waitFor(() => expect(panel("production").getByRole("status")).toHaveTextContent("已設定 LDAP_BIND_PASSWORD"));
    expect(panel("production").getByRole("status")).toHaveTextContent("憑證已補齊");
    expect(panel("production").getByLabelText("LDAP_BIND_PASSWORD 的新值")).toHaveValue("");
    expect(panel("production").queryByLabelText("正式環境缺少的憑證")).not.toBeInTheDocument();
    // 測試欄還是缺 LDAP_BIND_PASSWORD
    expect(panel("test").getByLabelText("測試環境缺少的憑證")).toHaveTextContent("LDAP_BIND_PASSWORD");
    expect(document.body.textContent).not.toContain(SECRET_VALUE);
    expect((document.body as HTMLElement).innerHTML).not.toContain(SECRET_VALUE);
    expect(within(screen.getByRole("table", { name: "正式環境應用憑證" })).getAllByText("已設定")).toHaveLength(2);
  });

  it("在測試欄送出：PUT 帶 environment=test", async () => {
    const api = mockApi(secretsRoutes({}, (environment) => ok(initial(environment as "test" | "production"))));
    const u = userEvent.setup();
    render(<ApplicationSecrets applicationId="a-1" />);
    await screen.findByRole("table", { name: "正式環境應用憑證" });
    await u.type(panel("test").getByLabelText("LDAP_BIND_PASSWORD 的新值"), "x");
    await u.click(panel("test").getByRole("button", { name: "設定" }));
    await waitFor(() => expect(api.calls.some((c) => c.method === "PUT")).toBe(true));
    expect(api.calls.find((c) => c.method === "PUT")!.url.searchParams.get("environment")).toBe("test");
  });

  it("值是空的不能送出", async () => {
    const api = mockApi(secretsRoutes());
    render(<ApplicationSecrets applicationId="a-1" />);
    const input = await screen.findByLabelText("LDAP_BIND_PASSWORD 的新值", { selector: "#secret-test-LDAP_BIND_PASSWORD" });
    expect(within(input.closest("tr")!).getByRole("button", { name: "設定" })).toBeDisabled();
    expect(api.calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("儲存失敗（422）顯示原因（只出現在送出的那一欄）", async () => {
    mockApi({
      ...secretsRoutes(),
      [`PUT ${SECRETS}`]: () => fail(422, "VALIDATION_ERROR", "憑證名稱不合格"),
    });
    const u = userEvent.setup();
    render(<ApplicationSecrets applicationId="a-1" />);
    await screen.findByRole("table", { name: "正式環境應用憑證" });
    await u.type(panel("production").getByLabelText("LDAP_BIND_PASSWORD 的新值"), "x");
    await u.click(panel("production").getByRole("button", { name: "設定" }));
    expect(await panel("production").findByRole("alert")).toHaveTextContent("憑證名稱不合格");
    expect(panel("test").queryByRole("alert")).not.toBeInTheDocument();
  });

  it("清除要頁內二次確認，確認後送 null", async () => {
    const api = mockApi(
      secretsRoutes({}, () =>
        ok({
          ...initial(),
          items: initial().items.map((item) => (item.name === "SMTP_PASSWORD" ? { ...item, is_set: false, updated_at: null, updated_by: null } : item)),
          missing: ["SMTP_PASSWORD", "LDAP_BIND_PASSWORD"],
        }),
      ),
    );
    const u = userEvent.setup();
    render(<ApplicationSecrets applicationId="a-1" />);
    await screen.findByRole("table", { name: "測試環境應用憑證" });
    await u.click(panel("test").getByRole("button", { name: "清除 SMTP_PASSWORD" }));
    const confirm = screen.getByRole("group", { name: "確認清除 SMTP_PASSWORD" });

    await u.click(within(confirm).getByRole("button", { name: "取消" }));
    expect(api.calls.some((c) => c.method === "PUT")).toBe(false);

    await u.click(panel("test").getByRole("button", { name: "清除 SMTP_PASSWORD" }));
    await u.click(within(screen.getByRole("group", { name: "確認清除 SMTP_PASSWORD" })).getByRole("button", { name: "確認清除" }));
    const put = api.calls.find((c) => c.method === "PUT")!;
    expect(JSON.parse(put.body!)).toEqual({ secrets: { SMTP_PASSWORD: null } });
    expect(put.url.searchParams.get("environment")).toBe("test");
    expect(await screen.findByText("已清除 SMTP_PASSWORD")).toBeInTheDocument();
  });

  it("can_edit=false（只有檢視）：不給輸入框", async () => {
    mockApi(secretsRoutes({ test: { ...initial("test"), can_edit: false }, production: { ...initial("production"), can_edit: false } }));
    render(<ApplicationSecrets applicationId="a-1" />);
    await screen.findByRole("table", { name: "測試環境應用憑證" });
    await screen.findByRole("table", { name: "正式環境應用憑證" });
    expect(screen.queryByLabelText(/的新值/)).not.toBeInTheDocument();
    expect(screen.getAllByText("沒有編輯權限")).toHaveLength(4);
  });
});

describe("應用程式中心的分頁", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    permissions = [];
  });

  const centerRoutes = () => ({
    "GET /api/v1/projects/p-1/application": () => ok(makeApplication()),
    "GET /api/v1/applications/a-1/services": () => ok([]),
    "GET /api/v1/applications/a-1/deployments": () => ok([], { page: 1, page_size: 20, total: 0 }),
    "GET /api/v1/applications/a-1/versions": () => ok([], { page: 1, page_size: 20, total: 0 }),
    "GET /api/v1/applications/a-1/secrets": () => ok(initial()),
  });

  it("沒有 app_secrets.manage：沒有「憑證設定」分頁；有「版本」分頁與 disabled 的發布按鈕", async () => {
    mockApi(centerRoutes());
    const u = userEvent.setup();
    render(<ApplicationCenter projectId="p-1" />);
    const nav = await screen.findByRole("navigation", { name: "應用程式中心分頁" });
    expect(within(nav).getByRole("button", { name: "版本" })).toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: "憑證設定" })).not.toBeInTheDocument();
    await u.click(within(nav).getByRole("button", { name: "版本" }));
    await screen.findByText("還沒有版本");
  });

  it("有 app_secrets.manage：出現「憑證設定」分頁並可切換", async () => {
    permissions = ["app_secrets.manage"];
    mockApi(centerRoutes());
    const u = userEvent.setup();
    render(<ApplicationCenter projectId="p-1" />);
    const nav = await screen.findByRole("navigation", { name: "應用程式中心分頁" });
    await u.click(within(nav).getByRole("button", { name: "憑證設定" }));
    expect(await screen.findByRole("table", { name: "測試環境應用憑證" })).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: "正式環境應用憑證" })).toBeInTheDocument();
    expect(within(nav).getByRole("button", { name: "憑證設定" })).toHaveAttribute("aria-current", "page");
  });

  it("?tab=secrets 沒有權限：直接顯示沒有權限，不呼叫 secrets API", async () => {
    const api = mockApi(centerRoutes());
    render(<ApplicationCenter projectId="p-1" initialTab="secrets" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("你沒有權限查看應用憑證");
    expect(api.calls.some((c) => c.key === "GET /api/v1/applications/a-1/secrets")).toBe(false);
  });
});
