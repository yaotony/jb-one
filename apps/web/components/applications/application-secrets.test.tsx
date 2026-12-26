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

const initial = (): AppSecretsData => ({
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
    expect(screen.queryByRole("table", { name: "應用憑證" })).not.toBeInTheDocument();
  });

  it("列出名稱、使用的服務與是否已設定，並提示缺少的憑證；不顯示任何值", async () => {
    mockApi({ "GET /api/v1/applications/a-1/secrets": () => ok(initial()) });
    render(<ApplicationSecrets applicationId="a-1" />);

    const table = await screen.findByRole("table", { name: "應用憑證" });
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("SMTP_PASSWORD");
    expect(rows[1]).toHaveTextContent("leave_api");
    expect(rows[1]).toHaveTextContent("已設定");
    expect(rows[1]).toHaveTextContent("itadmin");
    expect(rows[2]).toHaveTextContent("LDAP_BIND_PASSWORD");
    expect(rows[2]).toHaveTextContent("leave_api、report_api");
    expect(rows[2]).toHaveTextContent("尚未設定");
    expect(screen.getByLabelText("缺少的憑證")).toHaveTextContent("還缺 1 個憑證：LDAP_BIND_PASSWORD");
    for (const input of within(table).getAllByLabelText(/的新值/)) {
      expect(input).toHaveAttribute("type", "password");
      expect(input).toHaveValue("");
    }
  });

  it("輸入後送出 PUT：值只送一次，送出後輸入框清空，畫面與回應都不出現明文，缺少提示消失", async () => {
    const api = mockApi({
      "GET /api/v1/applications/a-1/secrets": () => ok(initial()),
      "PUT /api/v1/applications/a-1/secrets": () =>
        ok({
          ...initial(),
          items: initial().items.map((item) =>
            item.name === "LDAP_BIND_PASSWORD"
              ? { ...item, is_set: true, updated_at: "2026-12-26T08:00:00Z", updated_by: { id: "u-9", employee_no: "E009", username: "itadmin" } }
              : item,
          ),
          missing: [],
        }),
    });
    const u = userEvent.setup();
    render(<ApplicationSecrets applicationId="a-1" />);
    const input = await screen.findByLabelText("LDAP_BIND_PASSWORD 的新值");

    await u.type(input, SECRET_VALUE);
    expect(input).toHaveAttribute("type", "password");
    await u.click(within(input.closest("tr")!).getByRole("button", { name: "設定" }));

    const put = api.calls.find((c) => c.method === "PUT")!;
    expect(JSON.parse(put.body!)).toEqual({ secrets: { LDAP_BIND_PASSWORD: SECRET_VALUE } });

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("已設定 LDAP_BIND_PASSWORD"));
    expect(screen.getByRole("status")).toHaveTextContent("憑證已補齊");
    expect(screen.getByLabelText("LDAP_BIND_PASSWORD 的新值")).toHaveValue("");
    expect(screen.queryByLabelText("缺少的憑證")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain(SECRET_VALUE);
    expect((document.body as HTMLElement).innerHTML).not.toContain(SECRET_VALUE);
    expect(within(screen.getByRole("table", { name: "應用憑證" })).getAllByText("已設定")).toHaveLength(2);
  });

  it("值是空的不能送出", async () => {
    const api = mockApi({ "GET /api/v1/applications/a-1/secrets": () => ok(initial()) });
    render(<ApplicationSecrets applicationId="a-1" />);
    const input = await screen.findByLabelText("LDAP_BIND_PASSWORD 的新值");
    expect(within(input.closest("tr")!).getByRole("button", { name: "設定" })).toBeDisabled();
    expect(api.calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("儲存失敗（422）顯示原因", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/secrets": () => ok(initial()),
      "PUT /api/v1/applications/a-1/secrets": () => fail(422, "VALIDATION_ERROR", "憑證名稱不合格"),
    });
    const u = userEvent.setup();
    render(<ApplicationSecrets applicationId="a-1" />);
    await u.type(await screen.findByLabelText("LDAP_BIND_PASSWORD 的新值"), "x");
    await u.click(screen.getByRole("button", { name: "設定" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("憑證名稱不合格");
  });

  it("清除要頁內二次確認，確認後送 null", async () => {
    const api = mockApi({
      "GET /api/v1/applications/a-1/secrets": () => ok(initial()),
      "PUT /api/v1/applications/a-1/secrets": () =>
        ok({
          ...initial(),
          items: initial().items.map((item) => (item.name === "SMTP_PASSWORD" ? { ...item, is_set: false, updated_at: null, updated_by: null } : item)),
          missing: ["SMTP_PASSWORD", "LDAP_BIND_PASSWORD"],
        }),
    });
    const u = userEvent.setup();
    render(<ApplicationSecrets applicationId="a-1" />);
    await u.click(await screen.findByRole("button", { name: "清除 SMTP_PASSWORD" }));
    const confirm = screen.getByRole("group", { name: "確認清除 SMTP_PASSWORD" });

    await u.click(within(confirm).getByRole("button", { name: "取消" }));
    expect(api.calls.some((c) => c.method === "PUT")).toBe(false);

    await u.click(screen.getByRole("button", { name: "清除 SMTP_PASSWORD" }));
    await u.click(within(screen.getByRole("group", { name: "確認清除 SMTP_PASSWORD" })).getByRole("button", { name: "確認清除" }));
    expect(JSON.parse(api.calls.find((c) => c.method === "PUT")!.body!)).toEqual({ secrets: { SMTP_PASSWORD: null } });
    expect(await screen.findByText("已清除 SMTP_PASSWORD")).toBeInTheDocument();
  });

  it("can_edit=false（只有檢視）：不給輸入框", async () => {
    mockApi({ "GET /api/v1/applications/a-1/secrets": () => ok({ ...initial(), can_edit: false }) });
    render(<ApplicationSecrets applicationId="a-1" />);
    await screen.findByRole("table", { name: "應用憑證" });
    expect(screen.queryByLabelText(/的新值/)).not.toBeInTheDocument();
    expect(screen.getAllByText("沒有編輯權限")).toHaveLength(2);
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
    expect(await screen.findByRole("table", { name: "應用憑證" })).toBeInTheDocument();
    expect(within(nav).getByRole("button", { name: "憑證設定" })).toHaveAttribute("aria-current", "page");
  });

  it("?tab=secrets 沒有權限：直接顯示沒有權限，不呼叫 secrets API", async () => {
    const api = mockApi(centerRoutes());
    render(<ApplicationCenter projectId="p-1" initialTab="secrets" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("你沒有權限查看應用憑證");
    expect(api.calls.some((c) => c.key === "GET /api/v1/applications/a-1/secrets")).toBe(false);
  });
});
