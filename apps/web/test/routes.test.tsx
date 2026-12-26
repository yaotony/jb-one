import { render, screen, within } from "@testing-library/react";
import type { ComponentType } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import DashboardPage from "@/app/dashboard/page";
import HomePage from "@/app/page";
import LoginPage from "@/app/login/page";
import ProjectDetailPage from "@/app/projects/[id]/page";
import WorkspacePage from "@/app/projects/[id]/workspace/page";
import NewProjectPage from "@/app/projects/new/page";
import ProjectsPage from "@/app/projects/page";
import SettingsPage from "@/app/settings/page";
import { AppShell } from "@/components/layout/app-shell";
import { jsonResponse, readyOk } from "./helpers";
import { errorBody, listBody, makeMember, makeProject, ok, summaryAdmin } from "./project-fixtures";

let pathname = "/";
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));


/** 各頁會打不同端點；依路徑回應，沒有對應的回 404。 */
function routeFetch() {
  return vi.fn(async (input: RequestInfo | URL) => {
    const { pathname: path } = new URL(String(input));
    if (path === "/health/ready") return jsonResponse(readyOk);
    if (path === "/api/v1/dashboard/summary") return jsonResponse(ok(summaryAdmin));
    if (path === "/api/v1/projects") return jsonResponse(listBody([makeProject()]));
    if (path === "/api/v1/projects/p-1") return jsonResponse(ok(makeProject()));
    if (path === "/api/v1/projects/p-1/members") return jsonResponse(ok([makeMember()]));
    if (path === "/api/v1/projects/p-1/conversations") return jsonResponse(listBody([]));
    return jsonResponse(errorBody("NOT_FOUND", "找不到請求的資源"), 404);
  });
}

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
    vi.stubGlobal("fetch", routeFetch());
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

    // 會非同步載入資料的頁面，等它完成避免 act 警告
    if (path === "/dashboard") {
      await screen.findByText("所有依賴都可用");
      await screen.findByTestId("figure-projects");
    }
    if (path === "/projects") await screen.findByRole("link", { name: "請假系統" });
  });
});

describe("路由 /projects/new", () => {
  it("掛載成功，側欄「專案」維持高亮，有建立表單", () => {
    pathname = "/projects/new";
    vi.stubGlobal("fetch", routeFetch());
    render(
      <AppShell>
        <NewProjectPage />
      </AppShell>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "建立專案" })).toBeInTheDocument();
    const sidebar = screen.getByRole("complementary", { name: "側邊導覽" });
    expect(within(sidebar).getByRole("link", { current: "page" })).toHaveAttribute("href", "/projects");
    expect(screen.getByRole("form", { name: "建立專案" })).toBeInTheDocument();
  });
});

describe("路由 /projects/[id]", () => {
  it("掛載成功，顯示專案名稱與成員", async () => {
    pathname = "/projects/p-1";
    vi.stubGlobal("fetch", routeFetch());
    render(
      <AppShell>
        {await ProjectDetailPage({ params: Promise.resolve({ id: "p-1" }) })}
      </AppShell>,
    );
    expect(await screen.findByRole("heading", { level: 1, name: "請假系統" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: /專案成員/ })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "誰看得到這個專案" })).toBeInTheDocument();
  });
});

describe("路由 /projects/[id]/workspace", () => {
  it("掛載成功：三欄、麵包屑到 AI 開發工作區、側欄「專案」高亮", async () => {
    pathname = "/projects/p-1/workspace";
    vi.stubGlobal("fetch", routeFetch());
    render(
      <AppShell>
        {await WorkspacePage({ params: Promise.resolve({ id: "p-1" }) })}
      </AppShell>,
    );
    expect(await screen.findByRole("heading", { level: 1, name: "AI 開發工作區" })).toBeInTheDocument();
    expect(await screen.findByTestId("workspace")).toHaveClass("ws");
    expect(screen.getByText("送出需求後會在這裡看到 AI 的進度")).toBeInTheDocument();
    const crumbs = screen.getByRole("navigation", { name: "麵包屑" });
    expect(within(crumbs).getByText("AI 開發工作區")).toHaveAttribute("aria-current", "page");
    const sidebar = screen.getByRole("complementary", { name: "側邊導覽" });
    expect(within(sidebar).getByRole("link", { current: "page" })).toHaveAttribute("href", "/projects");
  });
});

describe("側欄選單", () => {
  it("未登入時列出全部十二個選項（登入後依權限過濾）", () => {
    pathname = "/";
    render(<AppShell>{null}</AppShell>);
    const links = within(screen.getByRole("navigation", { name: "主選單" })).getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      "/",
      "/login",
      "/dashboard",
      "/projects",
      "/agents",
      "/ops/monitoring",
      "/ops/incidents",
      "/ops/reports",
      "/ops/rules",
      "/ops/settings",
      "/settings",
      "/settings/audit",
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

  it("projects 沒有資料時顯示空狀態而不是假資料", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(listBody([]))));
    render(<ProjectsPage />);
    expect(await screen.findByText("你還沒有可見的專案")).toBeInTheDocument();
  });

  it("dashboard 的 /summary 沒有 users_count 時不顯示使用者數", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) =>
        new URL(String(input)).pathname === "/health/ready"
          ? jsonResponse(readyOk)
          : jsonResponse(ok({ projects_count: 2 })),
      ),
    );
    render(<DashboardPage />);
    expect(await screen.findByTestId("figure-projects")).toHaveTextContent("2");
    expect(screen.queryByText("使用者數")).not.toBeInTheDocument();
    await screen.findByText("所有依賴都可用");
  });

  it("settings 有設計系統範例區塊", () => {
    render(<SettingsPage />);
    expect(screen.getByRole("heading", { name: "設計系統" })).toBeInTheDocument();
    expect(screen.getByLabelText("工單範例")).toBeInTheDocument();
  });
});
