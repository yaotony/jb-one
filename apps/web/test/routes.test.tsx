import { render, screen, within } from "@testing-library/react";
import type { ComponentType } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import DashboardPage from "@/app/dashboard/page";
import HomePage from "@/app/page";
import LoginPage from "@/app/login/page";
import ProjectsPage from "@/app/projects/page";
import SettingsPage from "@/app/settings/page";
import { AppShell } from "@/components/layout/app-shell";
import { jsonResponse, readyOk } from "./helpers";

let pathname = "/";
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

const ROUTES: { path: string; Page: ComponentType; heading: string }[] = [
  { path: "/", Page: HomePage, heading: "JB One" },
  { path: "/login", Page: LoginPage, heading: "登入" },
  { path: "/dashboard", Page: DashboardPage, heading: "儀表板" },
  { path: "/projects", Page: ProjectsPage, heading: "專案" },
  { path: "/settings", Page: SettingsPage, heading: "設定" },
];

describe.each(ROUTES)("路由 $path", ({ path, Page, heading }) => {
  beforeEach(() => {
    vi.unstubAllEnvs();
    pathname = path;
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(readyOk)));
  });

  it("掛載成功且 layout（側欄、頂欄）存在", async () => {
    render(
      <AppShell>
        <Page />
      </AppShell>,
    );

    expect(screen.getByTestId("app-shell")).toBeInTheDocument();
    const sidebar = screen.getByRole("complementary", { name: "側邊導覽" });
    expect(sidebar).toBeInTheDocument();
    expect(screen.getByRole("banner")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "麵包屑" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "通知" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: heading })).toBeInTheDocument();
    expect(within(sidebar).getByRole("link", { current: "page" })).toHaveAttribute("href", path);

    // Dashboard 會非同步載入健康狀態，等它完成避免 act 警告
    if (path === "/dashboard") await screen.findByText("所有依賴都可用");
  });
});

describe("側欄選單", () => {
  it("只有五個選項", () => {
    pathname = "/";
    render(<AppShell>{null}</AppShell>);
    const links = within(screen.getByRole("navigation", { name: "主選單" })).getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      "/",
      "/login",
      "/dashboard",
      "/projects",
      "/settings",
    ]);
  });
});

describe("頁面內容", () => {
  it("login 有帳密表單與 Microsoft 登入按鈕", () => {
    pathname = "/login";
    vi.stubEnv("NEXT_PUBLIC_SSO_ENABLED", "true");
    render(<LoginPage />);
    expect(screen.getByLabelText("員工編號或電子郵件")).toBeInTheDocument();
    expect(screen.getByLabelText("密碼")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "使用 Microsoft 公司帳號登入" })).toBeInTheDocument();
  });

  it("projects 顯示空狀態而不是假資料", () => {
    render(<ProjectsPage />);
    expect(screen.getByText("尚未有資料")).toBeInTheDocument();
  });

  it("settings 有設計系統範例區塊", () => {
    render(<SettingsPage />);
    expect(screen.getByRole("heading", { name: "設計系統" })).toBeInTheDocument();
    expect(screen.getByLabelText("工單範例")).toBeInTheDocument();
  });
});
