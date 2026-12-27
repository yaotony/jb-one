import type { MeData } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { Sidebar } from "./sidebar";

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard" }));

const auth: { status: "loading" | "anonymous" | "authenticated"; me: MeData | null } = {
  status: "anonymous",
  me: null,
};
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ ...auth, signOut: async () => {} }),
}));

const me = (permissions: string[]): MeData => ({
  id: "u1",
  employee_no: "E001",
  username: "alice",
  email: "alice@example.com",
  status: "active",
  password_login_enabled: true,
  sso_bound: false,
  department: { id: "d1", code: "hr", name: "人資部" },
  roles: [{ code: "general_user", name: "General User" }],
  permissions,
});

const hrefs = () =>
  within(screen.getByRole("navigation", { name: "主選單" }))
    .getAllByRole("link")
    .map((a) => a.getAttribute("href"));

describe("Sidebar 使用 AuthProvider 的權限碼", () => {
  beforeEach(() => {
    auth.status = "anonymous";
    auth.me = null;
  });

  it("未登入：維持原狀（不過濾）", () => {
    render(<Sidebar />);
    expect(hrefs()).toContain("/settings");
    expect(hrefs()).toContain("/projects");
  });

  it("載入中：不過濾", () => {
    auth.status = "loading";
    render(<Sidebar />);
    expect(hrefs()).toContain("/settings");
  });

  it("General User 登入：看不到 /settings", () => {
    auth.status = "authenticated";
    auth.me = me(["projects.read", "projects.create"]);
    render(<Sidebar />);
    expect(hrefs()).not.toContain("/settings");
    expect(hrefs()).toContain("/projects");
  });

  it("System Admin 登入：看得到 /settings", () => {
    auth.status = "authenticated";
    auth.me = me(["projects.read", "settings.manage"]);
    render(<Sidebar />);
    expect(hrefs()).toContain("/settings");
  });

  it("應用程式中心不需要權限：只有 projects.read 的登入者也看得到", () => {
    auth.status = "authenticated";
    auth.me = me(["projects.read"]);
    render(<Sidebar />);
    expect(hrefs()).toContain("/applications");
  });

  it("QA 自動測試不需要權限（比照應用程式中心）：只有 projects.read 的登入者也看得到", () => {
    auth.status = "authenticated";
    auth.me = me(["projects.read"]);
    render(<Sidebar />);
    expect(hrefs()).toContain("/qa");
    expect(screen.getByRole("link", { name: /QA 自動測試/ })).toHaveAttribute("href", "/qa");
  });

  it("AI Agent 中心依 agents.read 顯示", () => {
    auth.status = "authenticated";
    auth.me = me(["projects.read"]);
    const { unmount } = render(<Sidebar />);
    expect(hrefs()).not.toContain("/agents");
    unmount();

    auth.me = me(["projects.read", "agents.read"]);
    render(<Sidebar />);
    expect(hrefs()).toContain("/agents");
    expect(screen.getByRole("link", { name: /AI Agent 中心/ })).toBeInTheDocument();
  });

  it("自動化中心依 automation.read 顯示，指向工作流程頁", () => {
    auth.status = "authenticated";
    auth.me = me(["projects.read", "integrations.manage"]);
    const { unmount } = render(<Sidebar />);
    expect(hrefs()).not.toContain("/automation/flows");
    expect(screen.queryByRole("link", { name: /自動化中心/ })).not.toBeInTheDocument();
    unmount();

    auth.me = me(["projects.read", "automation.read"]);
    render(<Sidebar />);
    expect(hrefs()).toContain("/automation/flows");
    expect(hrefs()).not.toContain("/automation/integrations");
    expect(screen.getByRole("link", { name: /自動化中心/ })).toBeInTheDocument();
  });
});
