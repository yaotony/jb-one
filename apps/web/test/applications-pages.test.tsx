import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ApplicationDetailPage from "@/app/applications/[id]/page";
import MyApplicationsPage from "@/app/applications/mine/page";
import ApplicationsPage from "@/app/applications/page";

import { departments, fail, mockApi, ok } from "./admin-helpers";
import { makePreview } from "./release-fixtures";
import { makeQaDetail, makeQaRun } from "./qa-fixtures";
import { makeApplication, makeDeployment, makeRoles, makeVersion, makeVersionDetail } from "./application-fixtures";

let pathname = "/applications";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const page = (total: number, p = 1) => ({ page: p, page_size: 20, total });

describe("全部應用 /applications", () => {
  beforeEach(() => {
    pathname = "/applications";
    permissions = [];
  });

  it("渲染欄位：null 顯示「—」、狀態膠囊文字、版本右對齊", async () => {
    mockApi({
      "GET /api/v1/applications": () =>
        ok(
          [
            makeApplication(),
            makeApplication({
              id: "a-2",
              code: "leave",
              name: "請假系統",
              status: "draft",
              test_version: null,
              latest_version: null,
              test_environment_status: null,
            }),
            makeApplication({ id: "a-3", code: "bad", name: "壞掉的", test_environment_status: "failed" }),
          ],
          page(3),
        ),
    });
    render(<ApplicationsPage />);

    expect(screen.getByRole("heading", { level: 1, name: "全部應用" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "應用程式中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/applications");

    const table = await screen.findByRole("table", { name: "應用列表" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(within(rows[0]!).getByRole("link", { name: "IT 需求單" })).toHaveAttribute("href", "/applications/a-1");
    expect(within(rows[0]!).getByText("it_request")).toHaveClass("data");
    expect(within(rows[0]!).getByText("v2")).toHaveClass("text-right");
    expect(within(rows[0]!).getByText("已部署")).toHaveAttribute("data-tone", "ok");
    expect(within(rows[1]!).getAllByText("—").length).toBe(2); // 測試版本與環境狀態
    expect(within(rows[2]!).getByText("部署失敗")).toHaveAttribute("data-tone", "bad");
    expect(screen.getByRole("navigation", { name: "分頁" })).toHaveTextContent("第 1 頁，共 3 筆");
    // 直開測試環境的連結只在「我的應用」
    expect(within(table).queryByRole("link", { name: /開啟測試環境/ })).not.toBeInTheDocument();
    // 沒有 departments.read：不顯示部門篩選
    expect(screen.queryByLabelText("部門")).not.toBeInTheDocument();
  });

  it("沒有資料：空狀態", async () => {
    mockApi({ "GET /api/v1/applications": () => ok([], page(0)) });
    render(<ApplicationsPage />);
    expect(await screen.findByText("還沒有你看得到的應用")).toBeInTheDocument();
  });

  it("輸入搜尋後帶 q、狀態篩選帶 status，並回到第 1 頁", async () => {
    const api = mockApi({ "GET /api/v1/applications": () => ok([makeApplication()], page(45)) });
    const u = userEvent.setup();
    render(<ApplicationsPage />);
    await screen.findByRole("table", { name: "應用列表" });

    await u.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(api.calls.at(-1)!.url.searchParams.get("page")).toBe("2"));

    await u.type(screen.getByLabelText("搜尋"), "請假");
    await waitFor(() => {
      const last = api.calls.at(-1)!.url.searchParams;
      expect(last.get("q")).toBe("請假");
      expect(last.get("page")).toBe("1");
    });

    await u.selectOptions(screen.getByLabelText("狀態"), "testing");
    await waitFor(() => expect(api.calls.at(-1)!.url.searchParams.get("status")).toBe("testing"));
    expect(api.calls.at(-1)!.url.searchParams.get("mine")).toBeNull();
  });

  it("有 departments.read：顯示部門篩選並帶 department_id", async () => {
    permissions = ["departments.read"];
    const api = mockApi({
      "GET /api/v1/applications": () => ok([makeApplication()], page(1)),
      "GET /api/v1/departments": () => ok(departments),
    });
    const u = userEvent.setup();
    render(<ApplicationsPage />);
    await screen.findByRole("table", { name: "應用列表" });
    const select = await screen.findByLabelText("部門");
    await waitFor(() => expect(within(select).getAllByRole("option")).toHaveLength(3));
    await u.selectOptions(select, "d-it");
    await waitFor(() => expect(api.calls.at(-1)!.url.searchParams.get("department_id")).toBe("d-it"));
  });

  it("後端失敗：顯示錯誤", async () => {
    mockApi({ "GET /api/v1/applications": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限") });
    render(<ApplicationsPage />);
    expect(await screen.findByText("無法載入應用列表")).toBeInTheDocument();
  });
});

describe("我的應用 /applications/mine", () => {
  beforeEach(() => {
    pathname = "/applications/mine";
    permissions = [];
  });

  it("請求帶 mine=true，分頁切換的 current 在「我的應用」", async () => {
    const api = mockApi({ "GET /api/v1/applications": () => ok([makeApplication()], page(1)) });
    render(<MyApplicationsPage />);
    expect(screen.getByRole("heading", { level: 1, name: "我的應用" })).toBeInTheDocument();
    await screen.findByRole("table", { name: "應用列表" });
    expect(api.calls[0]!.url.searchParams.get("mine")).toBe("true");
    const tabs = screen.getByRole("navigation", { name: "應用程式中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/applications/mine");
  });

  it("已部署的應用可直接開啟測試環境；未部署的不顯示", async () => {
    mockApi({
      "GET /api/v1/applications": () =>
        ok(
          [
            makeApplication(),
            makeApplication({
              id: "a-2",
              code: "leave",
              name: "請假系統",
              status: "draft",
              test_version_id: null,
              test_version: null,
              test_environment_status: null,
            }),
          ],
          page(2),
        ),
    });
    render(<MyApplicationsPage />);
    const table = await screen.findByRole("table", { name: "應用列表" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByRole("link", { name: "開啟測試環境：IT 需求單" })).toHaveAttribute(
      "href",
      "/apps/it_request/test",
    );
    expect(within(rows[0]!).queryByRole("link", { name: "開啟：IT 需求單" })).not.toBeInTheDocument();
    expect(within(rows[1]!).queryByRole("link", { name: /開啟測試環境/ })).not.toBeInTheDocument();
  });

  it("已發布的應用：「開啟」連到 /apps/{code}（正式），有測試版本時另有「開啟測試環境」", async () => {
    mockApi({
      "GET /api/v1/applications": () =>
        ok(
          [
            makeApplication({ status: "published", current_version_id: "v-2", current_version: 2 }),
            makeApplication({
              id: "a-3",
              code: "asset",
              name: "資產管理",
              status: "published",
              current_version_id: "v-9",
              current_version: 9,
              test_version_id: null,
              test_version: null,
            }),
          ],
          page(2),
        ),
    });
    render(<MyApplicationsPage />);
    const table = await screen.findByRole("table", { name: "應用列表" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByRole("link", { name: "開啟：IT 需求單" })).toHaveAttribute("href", "/apps/it_request");
    expect(within(rows[0]!).getByRole("link", { name: "開啟測試環境：IT 需求單" })).toHaveAttribute(
      "href",
      "/apps/it_request/test",
    );
    expect(within(rows[1]!).getByRole("link", { name: "開啟：資產管理" })).toHaveAttribute("href", "/apps/asset");
    expect(within(rows[1]!).queryByRole("link", { name: /開啟測試環境/ })).not.toBeInTheDocument();
  });

  it("沒有資料：空狀態說明", async () => {
    mockApi({ "GET /api/v1/applications": () => ok([], page(0)) });
    render(<MyApplicationsPage />);
    expect(await screen.findByText("你還沒有被指派任何應用角色")).toBeInTheDocument();
  });
});

function stubClipboard(writeText: () => Promise<void>) {
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
}

async function renderDetail() {
  pathname = "/applications/a-1";
  render(await ApplicationDetailPage({ params: Promise.resolve({ id: "a-1" }) }));
  await screen.findByRole("heading", { level: 1, name: "IT 需求單" });
}

const baseRoutes = () => ({
  "GET /api/v1/applications/a-1": () => ok(makeApplication()),
});

describe("應用明細 /applications/[id]", () => {
  beforeEach(() => {
    permissions = [];
  });

  it("標頭：代碼與狀態；有測試版本時「申請發布」可按", async () => {
    mockApi(baseRoutes());
    await renderDetail();
    expect(screen.getByText("代碼 it_request・狀態 測試中")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "申請發布" })).toBeEnabled();
  });

  it("按「申請發布」開啟對話框，預覽的是目前測試版本", async () => {
    const api = mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/releases/preview": () => ok(makePreview()),
    });
    await renderDetail();
    await userEvent.setup().click(screen.getByRole("button", { name: "申請發布" }));
    expect(await screen.findByRole("dialog", { name: "申請發布" })).toBeInTheDocument();
    await screen.findByText("v1 → v2");
    expect(api.calls.find((c) => c.key.endsWith("/releases/preview"))!.url.searchParams.get("version_id")).toBe("v-2");
  });

  it("沒有測試版本：「申請發布」disabled 並說明", async () => {
    mockApi({
      "GET /api/v1/applications/a-1": () => ok(makeApplication({ test_version_id: null, test_version: null })),
    });
    await renderDetail();
    expect(screen.getByRole("button", { name: "申請發布" })).toBeDisabled();
    expect(screen.getByText("先部署一個版本到測試環境才能申請發布")).toBeInTheDocument();
  });

  it("?tab=releases 直接開啟「發布」分頁", async () => {
    mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/releases": () => ok([], page(0)),
      "GET /api/v1/applications/a-1/deployments": () => ok([], page(0)),
    });
    pathname = "/applications/a-1";
    render(
      await ApplicationDetailPage({
        params: Promise.resolve({ id: "a-1" }),
        searchParams: Promise.resolve({ tab: "releases" }),
      }),
    );
    await screen.findByRole("heading", { level: 1, name: "IT 需求單" });
    expect(screen.getByRole("tab", { name: "發布" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("還沒有發布申請")).toBeInTheDocument();
  });

  it("有「測試」分頁（部署紀錄之後）；?tab=tests&run= 直接顯示該次 QA 執行明細", async () => {
    mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/qa/runs": () => ok([makeQaRun()], page(1)),
      "GET /api/v1/qa/runs/qa-1": () => ok(makeQaDetail()),
    });
    pathname = "/applications/a-1";
    render(
      await ApplicationDetailPage({
        params: Promise.resolve({ id: "a-1" }),
        searchParams: Promise.resolve({ tab: "tests", run: "qa-1" }),
      }),
    );
    await screen.findByRole("heading", { level: 1, name: "IT 需求單" });
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent);
    expect(tabs.indexOf("測試")).toBe(tabs.indexOf("部署紀錄") + 1);
    expect(screen.getByRole("tab", { name: "測試" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("table", { name: "案例結果" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "QA 執行明細" })).toHaveTextContent("v2 的 QA 執行");
  });

  it("?tab=versions&from=&to= 直接開啟版本比較（發布申請明細的深連結）", async () => {
    const api = mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/versions": () => ok([makeVersion()], page(1)),
      "GET /api/v1/applications/a-1/versions/compare": () =>
        ok({
          from_version: { id: "v-1", version: 1, git_commit_hash: null, dsl_version: "1.0" },
          to_version: { id: "v-2", version: 2, git_commit_hash: null, dsl_version: "1.0" },
          services: [],
          dsl_changes: [],
          dsl_changes_truncated: false,
        }),
    });
    pathname = "/applications/a-1";
    render(
      await ApplicationDetailPage({
        params: Promise.resolve({ id: "a-1" }),
        searchParams: Promise.resolve({ tab: "versions", from: "v-1", to: "v-2" }),
      }),
    );
    expect(await screen.findByRole("region", { name: "版本比較" })).toBeInTheDocument();
    const compare = api.calls.find((c) => c.key.endsWith("/versions/compare"))!;
    expect(compare.url.searchParams.get("from")).toBe("v-1");
    expect(compare.url.searchParams.get("to")).toBe("v-2");
  });

  it("不認得的 ?tab= 回到概覽", async () => {
    mockApi(baseRoutes());
    pathname = "/applications/a-1";
    render(
      await ApplicationDetailPage({
        params: Promise.resolve({ id: "a-1" }),
        searchParams: Promise.resolve({ tab: "nope" }),
      }),
    );
    await screen.findByRole("heading", { level: 1, name: "IT 需求單" });
    expect(screen.getByRole("tab", { name: "概覽" })).toHaveAttribute("aria-selected", "true");
  });

  it("404：找不到或沒有權限", async () => {
    mockApi({ "GET /api/v1/applications/a-1": () => fail(404, "NOT_FOUND", "找不到這個應用") });
    render(await ApplicationDetailPage({ params: Promise.resolve({ id: "a-1" }) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個應用，或你沒有權限查看");
  });

  it("分頁可切換，tab 有 aria-selected", async () => {
    mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/versions": () => ok([makeVersion()], page(1)),
      "GET /api/v1/applications/a-1/deployments": () => ok([], page(0)),
      "GET /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()),
    });
    const u = userEvent.setup();
    await renderDetail();

    const tabs = screen.getByRole("tablist");
    expect(within(tabs).getAllByRole("tab").map((t) => t.textContent)).toEqual([
      "概覽",
      "版本",
      "部署紀錄",
      "測試",
      "發布",
      "應用角色指派",
      "API",
    ]);
    expect(screen.getByRole("tab", { name: "概覽" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("link", { name: "開啟專案" })).toHaveAttribute("href", "/projects/p-1");

    await u.click(screen.getByRole("tab", { name: "版本" }));
    expect(screen.getByRole("tab", { name: "版本" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("table", { name: "版本列表" })).toBeInTheDocument();

    await u.click(screen.getByRole("tab", { name: "部署紀錄" }));
    expect(await screen.findByText("還沒有部署紀錄")).toBeInTheDocument();

    await u.click(screen.getByRole("tab", { name: "應用角色指派" }));
    expect(await screen.findByText(/角色來源：測試版本/)).toBeInTheDocument();
    expect(screen.getByRole("tabpanel")).toBeInTheDocument();
  });

  it("概覽：沒有資料的欄位顯示「—」", async () => {
    mockApi({
      "GET /api/v1/applications/a-1": () =>
        ok(
          makeApplication({
            status: "draft",
            test_version: null,
            latest_version: null,
            test_environment_status: null,
            environments: { test: null, production: null },
          }),
        ),
    });
    await renderDetail();
    const overview = screen.getByRole("region", { name: "基本資料" });
    expect(within(overview).getAllByText("—").length).toBe(1); // 最新版本；測試版本與狀態在「測試環境」卡
    const testCard = screen.getByRole("region", { name: "測試環境" });
    expect(testCard).toHaveTextContent("尚未部署");
    expect(within(testCard).getAllByText("—").length).toBe(2); // 狀態、最後部署時間
  });

  it("概覽改名與換負責人：只送有改的欄位（PATCH）", async () => {
    const api = mockApi({
      ...baseRoutes(),
      "PATCH /api/v1/applications/a-1": () => ok(makeApplication({ name: "新名稱", owner: { id: "u-9", employee_no: "E009", username: "carol" } })),
    });
    const u = userEvent.setup();
    await renderDetail();

    const name = screen.getByLabelText("應用名稱");
    await u.clear(name);
    await u.type(name, "新名稱");
    await u.type(screen.getByLabelText("負責人員工編號"), "E009");
    await u.click(screen.getByRole("button", { name: "儲存" }));

    expect(await screen.findByRole("heading", { level: 1, name: "新名稱" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("已儲存");
    const patch = api.calls.find((c) => c.method === "PATCH")!;
    expect(JSON.parse(patch.body!)).toEqual({ name: "新名稱", owner_employee_no: "E009" });
  });

  it("概覽只改負責人時不送 name；失敗顯示後端訊息；can_manage=false 沒有表單", async () => {
    const api = mockApi({
      ...baseRoutes(),
      "PATCH /api/v1/applications/a-1": () => fail(409, "CONFLICT", "停用的使用者不能當負責人"),
    });
    const u = userEvent.setup();
    await renderDetail();
    await u.type(screen.getByLabelText("負責人員工編號"), "E009");
    await u.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("停用的使用者不能當負責人");
    expect(JSON.parse(api.calls.find((c) => c.method === "PATCH")!.body!)).toEqual({ owner_employee_no: "E009" });
  });

  it("can_manage=false：概覽沒有修改表單", async () => {
    mockApi({ "GET /api/v1/applications/a-1": () => ok(makeApplication({ can_manage: false })) });
    await renderDetail();
    expect(screen.queryByRole("form", { name: "修改應用" })).not.toBeInTheDocument();
  });

  it("版本：檢視 DSL 顯示原文，複製呼叫 clipboard 並顯示「已複製」", async () => {
    const writeText = vi.fn(async () => {});
    mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/versions": () =>
        ok([makeVersion(), makeVersion({ id: "v-1", version: 1, status: "superseded", source_task_id: null, created_by: null, change_summary: null })], page(2)),
      "GET /api/v1/app-versions/v-2": () => ok(makeVersionDetail()),
    });
    const u = userEvent.setup();
    stubClipboard(writeText); // userEvent.setup() 會裝自己的 clipboard，所以要在它之後覆蓋
    await renderDetail();
    await u.click(screen.getByRole("tab", { name: "版本" }));

    const table = await screen.findByRole("table", { name: "版本列表" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByRole("link", { name: "12345678" })).toHaveAttribute(
      "href",
      "/agents/tasks/12345678-aaaa-bbbb-cccc-1234567890ab",
    );
    expect(within(rows[0]!).getByText("已部署")).toHaveAttribute("data-tone", "ok");
    expect(within(rows[1]!).getByText("已取代")).toHaveAttribute("data-tone", "gray");
    expect(within(rows[1]!).getAllByText("—").length).toBe(7); // 含發布申請與環境兩欄

    await u.click(within(rows[0]!).getByRole("button", { name: "檢視 DSL" }));
    const pre = await screen.findByLabelText("DSL 原文");
    expect(pre.textContent).toBe(JSON.stringify(makeVersionDetail().dsl, null, 2));

    await u.click(screen.getByRole("button", { name: "複製" }));
    expect(writeText).toHaveBeenCalledWith(JSON.stringify(makeVersionDetail().dsl, null, 2));
    expect(await screen.findByRole("status")).toHaveTextContent("已複製");

    await u.click(screen.getByRole("button", { name: "關閉" }));
    expect(screen.queryByLabelText("DSL 原文")).not.toBeInTheDocument();
  });

  it("版本：複製失敗顯示提示", async () => {
    mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/versions": () => ok([makeVersion()], page(1)),
      "GET /api/v1/app-versions/v-2": () => ok(makeVersionDetail()),
    });
    const u = userEvent.setup();
    stubClipboard(
      vi.fn(async () => {
        throw new Error("denied");
      }),
    );
    await renderDetail();
    await u.click(screen.getByRole("tab", { name: "版本" }));
    await u.click(await screen.findByRole("button", { name: "檢視 DSL" }));
    await screen.findByLabelText("DSL 原文");
    await u.click(screen.getByRole("button", { name: "複製" }));
    expect(await screen.findByRole("status")).toHaveTextContent("複製失敗，請手動選取");
  });

  it("部署紀錄：版本、環境「測試」、狀態膠囊與時間", async () => {
    mockApi({
      ...baseRoutes(),
      "GET /api/v1/applications/a-1/deployments": () =>
        ok([makeDeployment(), makeDeployment({ id: "dep-2", status: "queued", started_at: null, completed_at: null, deployed_by: null })], page(2)),
    });
    const u = userEvent.setup();
    await renderDetail();
    await u.click(screen.getByRole("tab", { name: "部署紀錄" }));
    const table = await screen.findByRole("table", { name: "部署紀錄" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByText("測試")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("已部署")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("排隊中")).toHaveAttribute("data-tone", "gray");
    expect(within(rows[1]!).getAllByText("—").length).toBe(3);
  });
});

describe("應用角色指派", () => {
  beforeEach(() => {
    permissions = [];
  });

  async function openRoles(routes: Record<string, () => Response>) {
    const api = mockApi({ ...baseRoutes(), ...routes });
    const u = userEvent.setup();
    await renderDetail();
    await u.click(screen.getByRole("tab", { name: "應用角色指派" }));
    return { api, u };
  }

  it("顯示角色來源與指派表格；DSL 已無的角色有警示膠囊", async () => {
    await openRoles({ "GET /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()) });
    expect(await screen.findByText(/角色來源：測試版本/)).toHaveTextContent("v2");
    const table = screen.getByRole("table", { name: "應用角色指派" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText("申請人")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("使用者")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("bob")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("DSL 已無此角色")).toHaveAttribute("data-tone", "warn");
    expect(within(rows[1]!).getByText("資訊部（含下層）")).toBeInTheDocument();
  });

  it("最新版本作為來源時文字不同", async () => {
    await openRoles({
      "GET /api/v1/applications/a-1/role-assignments": () =>
        ok(makeRoles({ role_source: { version_id: "v-3", version: 3, kind: "latest" } })),
    });
    expect(await screen.findByText(/角色來源：最新版本/)).toHaveTextContent("v3");
  });

  it("role_source 為 null：空狀態，沒有表單", async () => {
    await openRoles({
      "GET /api/v1/applications/a-1/role-assignments": () =>
        ok(makeRoles({ role_source: null, roles: [], assignments: [] })),
    });
    expect(await screen.findByText("這個應用還沒有版本，無法指派應用角色")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "加入應用角色指派" })).not.toBeInTheDocument();
  });

  it("can_manage=false：唯讀，沒有表單與移除", async () => {
    await openRoles({
      "GET /api/v1/applications/a-1/role-assignments": () =>
        ok(makeRoles({ can_manage: false, department_options: [], platform_role_options: [] })),
    });
    await screen.findByRole("table", { name: "應用角色指派" });
    expect(screen.queryByRole("form", { name: "加入應用角色指派" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /移除/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "儲存指派" })).not.toBeInTheDocument();
  });

  it("加入使用者（員工編號）後儲存：PUT 整組草稿，成功顯示「已儲存」", async () => {
    const saved = makeRoles();
    const { api, u } = await openRoles({
      "GET /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()),
      "PUT /api/v1/applications/a-1/role-assignments": () => ok(saved),
    });
    await screen.findByRole("form", { name: "加入應用角色指派" });
    await u.selectOptions(screen.getByLabelText("應用角色"), "it_staff");
    await u.type(screen.getByLabelText("員工編號"), "E123");
    await u.click(screen.getByRole("button", { name: "加入" }));
    expect(within(screen.getByRole("table", { name: "應用角色指派" })).getAllByRole("row")).toHaveLength(4);

    await u.click(screen.getByRole("button", { name: "儲存指派" }));
    expect(await screen.findByRole("status")).toHaveTextContent("已儲存");
    const put = api.calls.find((c) => c.method === "PUT")!;
    expect(JSON.parse(put.body!)).toEqual({
      assignments: [
        { role_code: "applicant", user_id: "u-2" },
        { role_code: "legacy_role", department_id: "d-1", include_descendants: true },
        { role_code: "it_staff", employee_no: "E123" },
      ],
    });
    // 回應覆蓋草稿
    expect(within(screen.getByRole("table", { name: "應用角色指派" })).getAllByRole("row")).toHaveLength(3);
  });

  it("加入部門（含下層）與平台角色；移除一筆", async () => {
    const { api, u } = await openRoles({
      "GET /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()),
      "PUT /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()),
    });
    await screen.findByRole("form", { name: "加入應用角色指派" });
    await u.click(screen.getByRole("button", { name: "移除 legacy_role 資訊部（含下層）" }));

    await u.click(screen.getByRole("radio", { name: "部門" }));
    await u.selectOptions(screen.getByLabelText("選擇部門"), "d-root");
    await u.click(screen.getByRole("checkbox", { name: "含下層部門" }));
    await u.click(screen.getByRole("button", { name: "加入" }));

    await u.click(screen.getByRole("radio", { name: "平台角色" }));
    await u.selectOptions(screen.getByLabelText("選擇平台角色"), "auditor");
    await u.click(screen.getByRole("button", { name: "加入" }));

    await u.click(screen.getByRole("button", { name: "儲存指派" }));
    await screen.findByRole("status");
    expect(JSON.parse(api.calls.find((c) => c.method === "PUT")!.body!)).toEqual({
      assignments: [
        { role_code: "applicant", user_id: "u-2" },
        { role_code: "applicant", department_id: "d-root", include_descendants: true },
        { role_code: "applicant", platform_role_code: "auditor" },
      ],
    });
  });

  it("沒填員工編號就加入：本地提示，不送出", async () => {
    const { api, u } = await openRoles({ "GET /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()) });
    await screen.findByRole("form", { name: "加入應用角色指派" });
    await u.click(screen.getByRole("button", { name: "加入" }));
    expect(screen.getByRole("alert")).toHaveTextContent("請輸入要指派的員工編號");
    expect(api.calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("PUT 422：顯示 message 與 details 的「path：message」", async () => {
    const { u } = await openRoles({
      "GET /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()),
      "PUT /api/v1/applications/a-1/role-assignments": () =>
        fail(422, "VALIDATION_ERROR", "應用角色指派有誤", [
          { path: "assignments[0].role_code", message: "DSL 沒有宣告應用角色 legacy_role" },
        ]),
    });
    await u.click(await screen.findByRole("button", { name: "儲存指派" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("應用角色指派有誤");
    expect(alert).toHaveTextContent("assignments[0].role_code：DSL 沒有宣告應用角色 legacy_role");
  });

  it("PUT 409：顯示 message", async () => {
    const { u } = await openRoles({
      "GET /api/v1/applications/a-1/role-assignments": () => ok(makeRoles()),
      "PUT /api/v1/applications/a-1/role-assignments": () => fail(409, "CONFLICT", "專案已封存"),
    });
    await u.click(await screen.findByRole("button", { name: "儲存指派" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("專案已封存");
  });
});
