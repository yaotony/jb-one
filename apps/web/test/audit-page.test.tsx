import type { AuditLogItem } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import AuditPage from "@/app/settings/audit/page";
import { AdminTabs } from "@/components/admin/admin-tabs";

import { fail, mockApi, ok, user } from "./admin-helpers";

let pathname = "/settings/audit";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));

let permissions: string[] = [];
let authStatus = "authenticated";
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: authStatus, me: authStatus === "authenticated" ? { permissions } : null, signOut: async () => {} }),
}));

const log = (over: Partial<AuditLogItem> = {}): AuditLogItem => ({
  id: "a-1",
  created_at: "2031-01-02T03:04:05Z",
  user: { id: "u-1", username: "王小明", employee_no: "E0001" },
  action: "user.created",
  resource_type: "user",
  resource_id: "u-9",
  ip: "10.0.0.8",
  request_id: "req-abc",
  details: { fields: ["email"], password: "[已移除]" },
  ...over,
});

const page = (total: number, p = 1) => ({ page: p, page_size: 50, total });

function routes(items: AuditLogItem[], total = items.length) {
  return mockApi({
    "GET /api/v1/audit-logs": () => ok(items, page(total)),
    "GET /api/v1/audit-logs/actions": () => ok(["auth.login.failed", "auth.login.succeeded", "user.created"]),
    "GET /api/v1/users": () => ok([user()], { page: 1, page_size: 100, total: 1 }),
  });
}

describe("操作稽核頁 /settings/audit", () => {
  beforeEach(() => {
    pathname = "/settings/audit";
    authStatus = "authenticated";
    permissions = ["audit_logs.read", "users.read"];
  });

  it("渲染標題、分頁切換（含稽核分頁）與稽核表格", async () => {
    routes([
      log(),
      log({ id: "a-2", user: null, action: "auth.login.failed", resource_type: "user", ip: null, request_id: null }),
    ]);
    render(<AuditPage />);

    expect(screen.getByRole("heading", { level: 1, name: "操作稽核" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "管理分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/settings/audit");

    const table = await screen.findByRole("table", { name: "稽核紀錄" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3); // 標題列 + 兩筆
    const [, first, second] = rows as [HTMLElement, HTMLElement, HTMLElement];
    expect(within(first).getByText("王小明")).toBeInTheDocument();
    expect(within(first).getByText("user.created")).toBeInTheDocument();
    expect(within(first).getByText("10.0.0.8")).toBeInTheDocument();
    expect(within(first).getByText("req-abc")).toBeInTheDocument();
    expect(within(first).getByText(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/)).toHaveClass("data");
    expect(within(second).getByText("系統")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "分頁" })).toHaveTextContent("共 2 筆");
  });

  it("展開看 details，再按一次收合", async () => {
    routes([log()]);
    render(<AuditPage />);
    const button = await screen.findByRole("button", { name: "展開 user.created 的細節" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(button);
    expect(screen.getByRole("button", { name: "收合 user.created 的細節" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/"fields"/)).toBeInTheDocument();
    expect(screen.getByText(/\[已移除\]/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "收合 user.created 的細節" }));
    expect(screen.queryByText(/"fields"/)).not.toBeInTheDocument();
  });

  it("沒有紀錄時顯示空狀態", async () => {
    routes([]);
    render(<AuditPage />);
    expect(await screen.findByText("沒有符合條件的稽核紀錄")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("篩選：套用後帶著條件重新查詢並回到第 1 頁；清除會還原", async () => {
    const { calls } = routes([log()], 120);
    render(<AuditPage />);
    await screen.findByRole("table", { name: "稽核紀錄" });
    // 操作者與動作下拉的選項要先載入
    await screen.findByRole("option", { name: "E0001 王小明" });
    await screen.findByRole("option", { name: "auth.login.failed" });

    // 先翻到第 2 頁，之後套用篩選要回到第 1 頁
    await userEvent.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(lastLogsCall(calls).searchParams.get("page")).toBe("2"));

    await userEvent.selectOptions(screen.getByLabelText("操作者"), "u-1");
    await userEvent.selectOptions(screen.getByLabelText("動作類型"), "auth.login.failed");
    await userEvent.type(screen.getByLabelText("資源類型"), "user");
    await userEvent.type(screen.getByLabelText("request_id"), "req-abc");
    await userEvent.type(screen.getByLabelText("起（含）"), "2031-01-01T00:00");
    await userEvent.type(screen.getByLabelText("迄（含）"), "2031-01-31T23:59");
    // 還沒按套用，不會查詢
    expect(lastLogsCall(calls).searchParams.get("user_id")).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "套用篩選" }));
    await waitFor(() => expect(lastLogsCall(calls).searchParams.get("user_id")).toBe("u-1"));
    const params = lastLogsCall(calls).searchParams;
    expect(params.get("action")).toBe("auth.login.failed");
    expect(params.get("resource_type")).toBe("user");
    expect(params.get("request_id")).toBe("req-abc");
    expect(params.get("page")).toBe("1");
    expect(params.get("page_size")).toBe("50");
    expect(new Date(params.get("from") ?? "").getTime()).toBe(new Date("2031-01-01T00:00").getTime());
    expect(new Date(params.get("to") ?? "").getTime()).toBe(new Date("2031-01-31T23:59").getTime());

    await userEvent.click(screen.getByRole("button", { name: "清除" }));
    await waitFor(() => expect(lastLogsCall(calls).searchParams.get("user_id")).toBeNull());
    expect(lastLogsCall(calls).searchParams.get("action")).toBeNull();
    expect(screen.getByLabelText("資源類型")).toHaveValue("");
  });

  it("後端回 403 時顯示錯誤訊息", async () => {
    mockApi({
      "GET /api/v1/audit-logs": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限"),
      "GET /api/v1/audit-logs/actions": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限"),
      "GET /api/v1/users": () => ok([], page(0)),
    });
    render(<AuditPage />);
    expect(await screen.findByText("無法載入稽核紀錄")).toBeInTheDocument();
    expect(screen.getAllByText("沒有執行此操作的權限").length).toBeGreaterThan(0);
  });

  it("沒有 audit_logs.read 的人看到無權限，且完全不呼叫 API", () => {
    permissions = ["users.read"];
    const { fn } = routes([]);
    render(<AuditPage />);
    expect(screen.getByText("沒有權限檢視操作稽核")).toBeInTheDocument();
    expect(fn).not.toHaveBeenCalled();
  });
});

describe("管理分頁", () => {
  it("沒有 audit_logs.read 時看不到「操作稽核」分頁", () => {
    permissions = ["users.manage"];
    authStatus = "authenticated";
    render(<AdminTabs />);
    expect(screen.queryByRole("link", { name: "操作稽核" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("link")).toHaveLength(4);
  });

  it("有 audit_logs.read 時多出「操作稽核」分頁", () => {
    permissions = ["audit_logs.read"];
    render(<AdminTabs />);
    expect(screen.getByRole("link", { name: "操作稽核" })).toHaveAttribute("href", "/settings/audit");
  });
});

function lastLogsCall(calls: { key: string; url: URL }[]): URL {
  const matched = calls.filter((call) => call.key === "GET /api/v1/audit-logs");
  const last = matched.at(-1);
  if (!last) throw new Error("尚未呼叫 audit-logs");
  return last.url;
}
