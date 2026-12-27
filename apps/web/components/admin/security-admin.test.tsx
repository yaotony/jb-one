import type { SecurityException, SecurityScan, SecuritySettings } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import SecurityAdminPage from "@/app/settings/security/page";
import { makeApplication } from "@/test/application-fixtures";
import { fail, mockApi, ok } from "@/test/admin-helpers";

import { EXCEPTION_DEFAULT_DAYS, localDateAfter } from "./security-admin";

vi.mock("next/navigation", () => ({ usePathname: () => "/settings/security" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const MANAGER = ["security.manage"];
const USER = { id: "u-1", employee_no: "E001", username: "alice" };

const settings = (over: Partial<SecuritySettings> = {}): SecuritySettings => ({
  severity_threshold: "high",
  updated_by: null,
  updated_at: "2026-12-20T03:00:00Z",
  can_manage: true,
  ...over,
});

const exception = (over: Partial<SecurityException> = {}): SecurityException => ({
  id: "ex-1",
  application_id: "a-1",
  application_code: "leave",
  application_name: "請假系統",
  tool: "semgrep",
  rule_id: "python.sql",
  package: null,
  reason: "誤報",
  expires_at: "2027-01-10T00:00:00Z",
  created_by: USER,
  created_at: "2026-12-20T03:00:00Z",
  revoked_at: null,
  revoked_by: null,
  status: "active",
  ...over,
});

const scan = (over: Partial<SecurityScan> = {}): SecurityScan => ({
  project_id: "p-1",
  application_id: "a-1",
  application_code: "leave",
  application_name: "請假系統",
  service_id: "s-1",
  service_name: "leave_api",
  build_id: "abcdef12-0000-0000-0000-000000000000",
  trigger: "agent",
  build_status: "failed",
  finished_at: "2026-12-24T03:04:18Z",
  checks: [],
  scan_status: "failed",
  finding_counts: { critical: 1, high: 2, medium: 0, low: 3, unknown: 0 },
  excepted_count: 4,
  ...over,
});

describe("資安掃描設定頁 /settings/security", () => {
  beforeEach(() => {
    permissions = [...MANAGER];
  });

  it("渲染三個分頁與管理分頁連結", async () => {
    mockApi({ "GET /api/v1/security/settings": () => ok(settings()) });
    render(<SecurityAdminPage />);
    expect(screen.getByRole("heading", { level: 1, name: "資安掃描" })).toBeInTheDocument();
    const tabs = screen.getByRole("tablist", { name: "資安掃描" });
    for (const name of ["門檻", "例外清單", "最近掃描"]) {
      expect(within(tabs).getByRole("tab", { name })).toBeInTheDocument();
    }
    expect(within(screen.getByRole("navigation", { name: "管理分頁" })).getByRole("link", { name: "資安掃描" })).toHaveAttribute(
      "href",
      "/settings/security",
    );
    expect(await screen.findByText("High 以上擋下", { selector: "strong" })).toBeInTheDocument();
  });

  it("沒有 security.manage：門檻唯讀並註明需要權限，不顯示儲存", async () => {
    permissions = [];
    mockApi({ "GET /api/v1/security/settings": () => ok(settings({ can_manage: false })) });
    render(<SecurityAdminPage />);
    expect(await screen.findByText("需要 security.manage 權限才能修改。")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Medium/ })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "儲存" })).not.toBeInTheDocument();
  });

  it("can_manage：改門檻後儲存，PUT body 帶 severity_threshold", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/security/settings": () => ok(settings()),
      "PUT /api/v1/security/settings": ({ body }) =>
        ok(settings({ severity_threshold: JSON.parse(body!).severity_threshold })),
    });
    render(<SecurityAdminPage />);
    const save = await screen.findByRole("button", { name: "儲存" });
    expect(save).toBeDisabled();
    await user.click(screen.getByRole("radio", { name: /Medium/ }));
    await user.click(save);
    expect(await screen.findByText(/門檻已儲存/)).toBeInTheDocument();
    const put = calls.find((call) => call.method === "PUT")!;
    expect(JSON.parse(put.body!)).toEqual({ severity_threshold: "medium" });
    expect(screen.getByText("Medium 以上擋下", { selector: "strong" })).toBeInTheDocument();
  });

  it("儲存被拒（403）時顯示錯誤", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/security/settings": () => ok(settings()),
      "PUT /api/v1/security/settings": () => fail(403, "FORBIDDEN", "需要 security.manage 權限"),
    });
    render(<SecurityAdminPage />);
    await user.click(await screen.findByRole("radio", { name: /Low/ }));
    await user.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("需要 security.manage 權限");
  });

  it("沒有權限時，例外分頁顯示說明且不打例外 API", async () => {
    permissions = [];
    const user = userEvent.setup();
    const { calls } = mockApi({ "GET /api/v1/security/settings": () => ok(settings({ can_manage: false })) });
    render(<SecurityAdminPage />);
    await user.click(screen.getByRole("tab", { name: "例外清單" }));
    expect(await screen.findByText(/需要 security\.manage 權限才能修改。例外清單/)).toBeInTheDocument();
    expect(calls.some((call) => call.url.pathname.includes("/exceptions"))).toBe(false);
  });

  it("例外清單顯示狀態；新增例外檢查必填，成功時 POST 正確的 body", async () => {
    const user = userEvent.setup();
    const created: string[] = [];
    const { calls } = mockApi({
      "GET /api/v1/security/settings": () => ok(settings()),
      "GET /api/v1/security/exceptions": () =>
        ok(
          [
            exception(),
            exception({ id: "ex-2", rule_id: "CVE-1", status: "expired" }),
            exception({ id: "ex-3", rule_id: "CVE-2", status: "revoked" }),
          ],
          { total: 3 },
        ),
      "GET /api/v1/applications": () => ok([makeApplication({ id: "a-1", name: "請假系統", code: "leave" })], { total: 1 }),
      "POST /api/v1/security/exceptions": ({ body }) => {
        created.push(body!);
        return ok(exception({ id: "ex-9" }), {}, 201);
      },
    });
    render(<SecurityAdminPage />);
    await user.click(screen.getByRole("tab", { name: "例外清單" }));
    const table = await screen.findByRole("table", { name: "例外清單" });
    expect(within(screen.getByTestId("exception-ex-1")).getByText("生效中")).toBeInTheDocument();
    expect(within(screen.getByTestId("exception-ex-2")).getByText("已到期")).toBeInTheDocument();
    expect(within(screen.getByTestId("exception-ex-3")).getByText("已撤銷")).toBeInTheDocument();
    expect(within(screen.getByTestId("exception-ex-3")).queryByRole("button", { name: /撤銷/ })).not.toBeInTheDocument();
    expect(table).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "新增例外" }));
    const form = screen.getByRole("form", { name: "新增例外" });
    await within(form).findByRole("option", { name: "請假系統（leave）" });
    expect(within(form).getByLabelText("到期日")).toHaveValue(localDateAfter(EXCEPTION_DEFAULT_DAYS));

    // 必填：沒選應用、沒規則、沒理由都不會送出
    await user.click(within(form).getByRole("button", { name: "新增" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("請選擇應用");
    await user.selectOptions(within(form).getByLabelText("應用"), "a-1");
    await user.click(within(form).getByRole("button", { name: "新增" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("請填寫規則 ID");
    await user.type(within(form).getByLabelText("規則 ID"), "python.sql");
    await user.click(within(form).getByRole("button", { name: "新增" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("請填寫理由");
    expect(created).toHaveLength(0);

    await user.type(within(form).getByLabelText("理由"), "誤報，已與資安確認");
    await user.selectOptions(within(form).getByLabelText("工具"), "trivy_image");
    await user.type(within(form).getByLabelText("套件（選填）"), "openssl");
    await user.click(within(form).getByRole("button", { name: "新增" }));

    expect(await screen.findByText("已新增例外")).toBeInTheDocument();
    expect(created).toHaveLength(1);
    const body = JSON.parse(created[0]!);
    expect(body).toMatchObject({
      application_id: "a-1",
      tool: "trivy_image",
      rule_id: "python.sql",
      package: "openssl",
      reason: "誤報，已與資安確認",
    });
    const days = (new Date(body.expires_at).getTime() - Date.now()) / 86_400_000;
    expect(days).toBeGreaterThan(28);
    expect(days).toBeLessThanOrEqual(30);
    // 新增後重新載入列表
    expect(calls.filter((call) => call.key === "GET /api/v1/security/exceptions")).toHaveLength(2);
  });

  it("到期日超過 90 天不送出", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/security/settings": () => ok(settings()),
      "GET /api/v1/security/exceptions": () => ok([], { total: 0 }),
      "GET /api/v1/applications": () => ok([makeApplication({ id: "a-1", name: "請假系統", code: "leave" })], { total: 1 }),
    });
    render(<SecurityAdminPage />);
    await user.click(screen.getByRole("tab", { name: "例外清單" }));
    await user.click(await screen.findByRole("button", { name: "新增例外" }));
    const form = screen.getByRole("form", { name: "新增例外" });
    await within(form).findByRole("option", { name: "請假系統（leave）" });
    await user.selectOptions(within(form).getByLabelText("應用"), "a-1");
    await user.type(within(form).getByLabelText("規則 ID"), "r");
    await user.type(within(form).getByLabelText("理由"), "x");
    const date = within(form).getByLabelText("到期日");
    await user.clear(date);
    await user.type(date, localDateAfter(120));
    await user.click(within(form).getByRole("button", { name: "新增" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("90 天內");
    expect(calls.some((call) => call.method === "POST")).toBe(false);
  });

  it("撤銷要先確認，確認後才送 DELETE", async () => {
    const user = userEvent.setup();
    let revoked = false;
    const { calls } = mockApi({
      "GET /api/v1/security/settings": () => ok(settings()),
      "GET /api/v1/security/exceptions": () => ok([exception({ status: revoked ? "revoked" : "active" })], { total: 1 }),
      "DELETE /api/v1/security/exceptions/ex-1": () => {
        revoked = true;
        return ok(exception({ status: "revoked" }));
      },
    });
    render(<SecurityAdminPage />);
    await user.click(screen.getByRole("tab", { name: "例外清單" }));
    await user.click(await screen.findByRole("button", { name: "撤銷 python.sql" }));
    expect(calls.some((call) => call.method === "DELETE")).toBe(false);

    const confirm = screen.getByRole("alertdialog");
    await user.click(within(confirm).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(calls.some((call) => call.method === "DELETE")).toBe(false);

    await user.click(screen.getByRole("button", { name: "撤銷 python.sql" }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "撤銷例外" }));
    expect(await screen.findByText(/已撤銷 請假系統 的例外 python\.sql/)).toBeInTheDocument();
    expect(calls.filter((call) => call.method === "DELETE")).toHaveLength(1);
    await waitFor(() => expect(within(screen.getByTestId("exception-ex-1")).getByText("已撤銷")).toBeInTheDocument());
  });

  it("最近掃描：表格顯示結果、各嚴重度數量、已例外數與連結（登入即可看）", async () => {
    permissions = [];
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/security/settings": () => ok(settings({ can_manage: false })),
      "GET /api/v1/security/scans": () =>
        ok(
          [
            scan(),
            scan({
              service_id: "s-2",
              service_name: "leave_page",
              scan_status: "error",
              finding_counts: { critical: 0, high: 0, medium: 0, low: 0, unknown: 0 },
              excepted_count: 0,
              build_status: "passed",
            }),
            scan({ service_id: "s-3", service_name: "old", scan_status: "not_run", finished_at: null }),
          ],
          { total: 3 },
        ),
    });
    render(<SecurityAdminPage />);
    await user.click(screen.getByRole("tab", { name: "最近掃描" }));
    await screen.findByRole("table", { name: "最近掃描" });
    const row = screen.getByTestId("scan-s-1");
    expect(row).toHaveTextContent("leave_api");
    expect(row).toHaveTextContent("未通過");
    expect(within(row).getByRole("link", { name: "請假系統" })).toHaveAttribute("href", "/applications/a-1");
    const cells = within(row).getAllByRole("cell").map((cell) => cell.textContent);
    expect(within(row).getByRole("link", { name: "建置 abcdef12" })).toHaveAttribute(
      "href",
      "/projects/p-1/application?build=abcdef12-0000-0000-0000-000000000000&service=s-1",
    );
    expect(cells.slice(4, 9)).toEqual(["1", "2", "0", "3", "0"]);
    expect(cells[9]).toBe("4");
    expect(within(screen.getByTestId("scan-s-2")).getByText("無法執行")).toBeInTheDocument();
    expect(within(screen.getByTestId("scan-s-3")).getByText("未掃描")).toBeInTheDocument();
  });
});
