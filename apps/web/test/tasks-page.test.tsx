import type { AgentItem, Project, TaskListItem } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import TasksPage from "@/app/agents/tasks/page";

import { mockApi, ok } from "./admin-helpers";

vi.mock("next/navigation", () => ({ usePathname: () => "/agents/tasks" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: "u-me", permissions }, signOut: async () => {} }),
}));

const IT_ADMIN = ["agents.read", "agents.manage", "ai.usage.read", "ai.tasks.manage"];
const AUDITOR = ["agents.read", "ai.usage.read"];

const item = (over: Partial<TaskListItem> = {}): TaskListItem => ({
  id: "t-1",
  project_id: "p-1",
  project_name: "設備管理專案",
  incident_id: null,
  created_by: "u-1",
  creator_username: "王小明",
  creator_employee_no: "E0001",
  agent_code: "A01",
  current_agent_code: "A02",
  current_stage: "requirement",
  current_stage_name: "需求分析",
  name: "AI 生成",
  status: "succeeded",
  error: null,
  cancel_requested: false,
  retry_count: 0,
  max_retries: 2,
  queue_position: null,
  created_at: "2026-12-20T01:00:00Z",
  started_at: "2026-12-20T01:00:05Z",
  completed_at: "2026-12-20T01:02:00Z",
  input_tokens: 12000,
  output_tokens: 3400,
  cost_twd: 12.5,
  ...over,
});

const project = (id: string, name: string) => ({ id, name }) as Project;
const agent = (code: string, name: string) => ({ code, name }) as AgentItem;

function routes(handler: (url: URL) => Response) {
  return {
    "GET /api/v1/ai/tasks": ({ url }: { url: URL }) => handler(url),
    "GET /api/v1/projects": () => ok([project("p-1", "設備管理專案"), project("p-2", "請假系統")]),
    "GET /api/v1/agents": () => ok([agent("A01", "Orchestrator"), agent("A02", "Requirement Agent")]),
  };
}

const page = (items: TaskListItem[], total = items.length, current = 1) =>
  ok(items, { page: current, page_size: 20, total });

describe("任務管理頁 /agents/tasks", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  it("渲染分頁順序、欄位、狀態、發起人、Agent（階段）、Token 與成本，列連到明細", async () => {
    mockApi(
      routes(() =>
        page([
          item(),
          item({
            id: "t-2",
            project_name: "請假系統",
            status: "failed",
            error: { code: "timeout", message: "模型逾時", stage: "requirement" },
            completed_at: null,
          }),
          item({ id: "t-3", status: "queued", queue_position: 2, started_at: null, completed_at: null, input_tokens: 0, output_tokens: 0, cost_twd: 0 }),
        ]),
      ),
    );
    render(<TasksPage />);

    expect(screen.getByRole("heading", { level: 1, name: "任務管理" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "AI Agent 中心分頁" });
    expect(within(tabs).getAllByRole("link").map((a) => a.textContent)).toEqual(["Agent 管理", "任務管理", "模型管理"]);
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/agents/tasks");

    const table = await screen.findByRole("table", { name: "任務清單" });
    for (const header of ["專案", "發起人", "Agent（階段）", "狀態", "開始", "結束", "Token（輸入／輸出）", "成本"]) {
      expect(within(table).getByRole("columnheader", { name: header })).toBeInTheDocument();
    }
    const first = screen.getByTestId("task-t-1");
    expect(first).toHaveTextContent("設備管理專案");
    expect(first).toHaveTextContent("王小明");
    expect(first).toHaveTextContent("E0001");
    expect(first).toHaveTextContent("A02");
    expect(first).toHaveTextContent("需求分析");
    expect(first).toHaveTextContent("已完成");
    expect(first).toHaveTextContent("12,000 / 3,400");
    expect(first).toHaveTextContent("NT$12.50");
    expect(within(first).getByRole("link", { name: "設備管理專案" })).toHaveAttribute("href", "/agents/tasks/t-1");
    expect(screen.getByTestId("task-t-2")).toHaveTextContent("失敗");
    expect(screen.getByTestId("task-t-2")).toHaveTextContent("模型逾時");
    expect(screen.getByTestId("task-t-3")).toHaveTextContent("排隊中");
    expect(screen.getByTestId("task-t-3")).toHaveTextContent("第 2 位");
  });

  it("A12 維運診斷任務：專案為 null 不壞、連回異常紀錄；Agent 篩選可選 A12 並帶進查詢", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi(
      routes(() =>
        page([
          item({ id: "t-a12", project_id: null, project_name: null, incident_id: "inc-7", agent_code: "A12", current_agent_code: null, current_stage_name: null, name: "異常診斷" }),
          item(),
        ]),
      ),
    );
    render(<TasksPage />);
    const row = within(await screen.findByTestId("task-t-a12"));
    expect(row.getByRole("link", { name: "—（維運診斷）" })).toHaveAttribute("href", "/agents/tasks/t-a12");
    expect(row.getByRole("link", { name: "異常紀錄" })).toHaveAttribute("href", "/ops/incidents/inc-7");
    expect(within(screen.getByTestId("task-t-1")).queryByRole("link", { name: "異常紀錄" })).not.toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Agent"), "A12");
    await user.click(screen.getByRole("button", { name: "套用篩選" }));
    await waitFor(() => {
      const last = calls.filter((c) => c.key === "GET /api/v1/ai/tasks").at(-1)!;
      expect(last.url.searchParams.get("agent_code")).toBe("A12");
    });
  });

  it("篩選：狀態、專案、Agent、時間區間都帶進查詢，換條件回到第 1 頁；清除還原", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi(routes(() => page([item()])));
    render(<TasksPage />);
    await screen.findByRole("table", { name: "任務清單" });
    // 專案與 Agent 選項載入後才能選
    await screen.findByRole("option", { name: "請假系統" });
    await screen.findByRole("option", { name: "A02 Requirement Agent" });

    await user.selectOptions(screen.getByLabelText("狀態"), "failed");
    await user.selectOptions(screen.getByLabelText("專案"), "p-2");
    await user.selectOptions(screen.getByLabelText("Agent"), "A02");
    await user.type(screen.getByLabelText("建立時間起"), "2026-12-01T08:00");
    await user.type(screen.getByLabelText("建立時間迄"), "2026-12-31T18:00");
    await user.click(screen.getByRole("button", { name: "套用篩選" }));

    await waitFor(() => {
      const last = calls.filter((c) => c.key === "GET /api/v1/ai/tasks").at(-1)!;
      expect(last.url.searchParams.get("status")).toBe("failed");
      expect(last.url.searchParams.get("project_id")).toBe("p-2");
      expect(last.url.searchParams.get("agent_code")).toBe("A02");
      expect(last.url.searchParams.get("page")).toBe("1");
      expect(new Date(last.url.searchParams.get("from") ?? "").getTime()).toBe(new Date("2026-12-01T08:00").getTime());
      expect(new Date(last.url.searchParams.get("to") ?? "").getTime()).toBe(new Date("2026-12-31T18:00").getTime());
    });

    await user.click(screen.getByRole("button", { name: "清除" }));
    await waitFor(() => {
      const last = calls.filter((c) => c.key === "GET /api/v1/ai/tasks").at(-1)!;
      expect(last.url.searchParams.has("status")).toBe(false);
      expect(last.url.searchParams.has("project_id")).toBe(false);
    });
  });

  it("排序：選成本高到低會帶 sort=-cost_twd", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi(routes(() => page([item()])));
    render(<TasksPage />);
    await screen.findByRole("table", { name: "任務清單" });
    expect(calls.find((c) => c.key === "GET /api/v1/ai/tasks")?.url.searchParams.get("sort")).toBe("-created_at");
    await user.selectOptions(screen.getByLabelText("排序"), "cost_desc");
    await waitFor(() => {
      expect(calls.filter((c) => c.key === "GET /api/v1/ai/tasks").at(-1)?.url.searchParams.get("sort")).toBe("-cost_twd");
    });
  });

  it("分頁：共幾筆、第幾頁，上一頁／下一頁換頁查詢", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi(
      routes((url) => {
        const current = Number(url.searchParams.get("page"));
        return page([item({ id: `t-p${current}`, project_name: `第 ${current} 頁專案` })], 45, current);
      }),
    );
    render(<TasksPage />);
    expect(await screen.findByText("第 1 頁專案")).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "分頁" });
    expect(nav).toHaveTextContent("共 45 筆");
    expect(nav).toHaveTextContent("1 / 3");
    expect(within(nav).getByRole("button", { name: "上一頁" })).toBeDisabled();

    await user.click(within(nav).getByRole("button", { name: "下一頁" }));
    expect(await screen.findByText("第 2 頁專案")).toBeInTheDocument();
    expect(calls.filter((c) => c.key === "GET /api/v1/ai/tasks").at(-1)?.url.searchParams.get("page")).toBe("2");
    await user.click(screen.getByRole("button", { name: "上一頁" }));
    expect(await screen.findByText("第 1 頁專案")).toBeInTheDocument();
  });

  it("沒有資料：空狀態；有篩選時提示換條件", async () => {
    const user = userEvent.setup();
    mockApi(routes(() => page([])));
    render(<TasksPage />);
    expect(await screen.findByText("目前還沒有任何 AI 任務。")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("狀態"), "failed");
    await user.click(screen.getByRole("button", { name: "套用篩選" }));
    expect(await screen.findByText(/換個條件/)).toBeInTheDocument();
  });

  it("Auditor（agents.read）可看列表", async () => {
    permissions = [...AUDITOR];
    mockApi(routes(() => page([item()])));
    render(<TasksPage />);
    expect(await screen.findByRole("table", { name: "任務清單" })).toBeInTheDocument();
  });

  it("沒有 ai.tasks.manage 也沒有 agents.read：顯示無權限，不呼叫 API", async () => {
    permissions = ["projects.read", "conversations.read"];
    const { fn } = mockApi({});
    render(<TasksPage />);
    expect(await screen.findByText("沒有權限檢視任務管理")).toBeInTheDocument();
    expect(fn).not.toHaveBeenCalled();
  });

  it("API 失敗：顯示錯誤而不是空表", async () => {
    mockApi({
      "GET /api/v1/ai/tasks": () =>
        new Response(JSON.stringify({ success: false, error: { code: "FORBIDDEN", message: "沒有執行此操作的權限", details: [] } }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        }),
      "GET /api/v1/projects": () => ok([]),
      "GET /api/v1/agents": () => ok([]),
    });
    render(<TasksPage />);
    expect(await screen.findByText("無法載入任務")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "任務清單" })).not.toBeInTheDocument();
  });
});
