import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import AutomationFlowsPage from "@/app/automation/flows/page";

import { mockApi, ok } from "./admin-helpers";
import { flow, project } from "./automation-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/automation/flows" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const flows = [
  flow({
    status: "active",
    active_version: 1,
    last_run: {
      id: "r-1",
      status: "failed",
      started_at: "2026-12-21T01:00:00Z",
      finished_at: null,
      created_at: "2026-12-21T01:00:00Z",
    },
  }),
  flow({
    id: "f-2",
    name: "每日報表",
    trigger_event_type: "schedule.tick",
    cron: "0 9 * * *",
    status: "disabled",
    next_run_at: null,
  }),
];

const routes = (projects = [project()]) => ({
  "GET /api/v1/projects": () => ok(projects, { total: projects.length }),
  "GET /api/v1/automation-flows": () => ok(flows, { page: 1, page_size: 20, total: 2, schedule_timezone: "Asia/Taipei" }),
});

describe("自動化中心 › 工作流程 /automation/flows", () => {
  beforeEach(() => {
    permissions = ["automation.read", "projects.read"];
  });

  it("渲染分頁、表格欄位、狀態與觸發標籤", async () => {
    mockApi(routes());
    render(<AutomationFlowsPage />);
    expect(screen.getByRole("heading", { level: 1, name: "工作流程" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "自動化中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/automation/flows");
    expect(within(tabs).getByRole("link", { name: "排程管理" })).toHaveAttribute("href", "/automation/schedules");

    const table = await screen.findByRole("table", { name: "流程清單" });
    for (const header of ["專案", "名稱", "觸發", "狀態", "最近執行", "下次執行"]) {
      expect(within(table).getByRole("columnheader", { name: header })).toBeInTheDocument();
    }
    const first = screen.getByTestId("flow-f-1");
    expect(within(first).getByRole("link", { name: "確認通知" })).toHaveAttribute("href", "/automation/flows/f-1");
    expect(first).toHaveTextContent("規格文件確認");
    expect(first).toHaveTextContent("啟用中");
    expect(first).toHaveTextContent("失敗");
    const second = screen.getByTestId("flow-f-2");
    expect(second).toHaveTextContent("排程");
    expect(second).toHaveTextContent("0 9 * * *");
    expect(second).toHaveTextContent("已停用");
    expect(second).toHaveTextContent("尚未執行");
  });

  it("可寫入的專案 owner 看得到「新增流程」", async () => {
    mockApi(routes());
    render(<AutomationFlowsPage />);
    expect(await screen.findByRole("link", { name: "新增流程" })).toHaveAttribute("href", "/automation/flows/new");
  });

  it("沒有可寫入專案也沒有 automation.manage：不顯示新增", async () => {
    mockApi(routes([project({ can_write: false, my_role: "member" })]));
    render(<AutomationFlowsPage />);
    await screen.findByRole("table", { name: "流程清單" });
    expect(screen.queryByRole("link", { name: "新增流程" })).not.toBeInTheDocument();
  });

  it("IT Admin（automation.manage）即使不是成員也看得到新增", async () => {
    permissions = ["automation.read", "automation.manage"];
    mockApi(routes([project({ can_write: false, my_role: null })]));
    render(<AutomationFlowsPage />);
    expect(await screen.findByRole("link", { name: "新增流程" })).toBeInTheDocument();
  });

  it("篩選會帶 query 參數", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi(routes());
    render(<AutomationFlowsPage />);
    await screen.findByRole("table", { name: "流程清單" });
    await user.selectOptions(screen.getByLabelText("狀態"), "active");
    await user.selectOptions(screen.getByLabelText("觸發"), "schedule.tick");
    await waitFor(() => {
      const last = calls.filter((call) => call.key === "GET /api/v1/automation-flows").at(-1)!;
      expect(last.url.searchParams.get("status")).toBe("active");
      expect(last.url.searchParams.get("trigger_event_type")).toBe("schedule.tick");
    });
  });

  it("沒有 automation.read：顯示無權限且不呼叫 API", async () => {
    permissions = ["projects.read"];
    const { fn } = mockApi({});
    render(<AutomationFlowsPage />);
    expect(await screen.findByText("沒有權限檢視自動化中心")).toBeInTheDocument();
    expect(fn).not.toHaveBeenCalled();
  });
});
