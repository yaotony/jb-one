import type { AgentItem } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import AgentsPage from "@/app/agents/page";

import { fail, mockApi, ok } from "./admin-helpers";

vi.mock("next/navigation", () => ({ usePathname: () => "/agents" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const IT_ADMIN = ["agents.read", "agents.manage", "ai.usage.read"];
const AUDITOR = ["agents.read", "ai.usage.read"];
const MODELS = ["claude-opus-5-5", "claude-sonnet-5-5"];

const agent = (over: Partial<AgentItem> = {}): AgentItem => ({
  id: "a-01",
  code: "A01",
  name: "Orchestrator",
  agent_type: "orchestrator",
  model_provider: "anthropic",
  model_name: "claude-sonnet-5-5",
  token_budget: 200000,
  timeout_seconds: 600,
  max_retries: 2,
  status: "enabled",
  implemented: true,
  platform_logic: false,
  description: "任務編排",
  calls_7d: 12,
  cost_7d_twd: 34.5,
  updated_at: "2026-12-01T00:00:00Z",
  ...over,
});

const list = (): AgentItem[] => [
  agent(),
  agent({ id: "a-02", code: "A02", name: "Requirement Agent", description: "需求分析", status: "disabled" }),
  agent({
    id: "a-03",
    code: "A03",
    name: "Architect Agent",
    description: "架構設計",
    status: "disabled",
    implemented: false,
    calls_7d: 0,
    cost_7d_twd: 0,
  }),
];

const listRoute = (items: AgentItem[] = list()) => () => ok(items, { total: items.length, allowed_models: MODELS });

describe("Agent 管理頁 /agents", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  it("渲染分頁、說明文字、列表欄位、狀態與 7 日成本，沒有建立入口", async () => {
    mockApi({ "GET /api/v1/agents": listRoute() });
    render(<AgentsPage />);

    expect(screen.getByRole("heading", { level: 1, name: "Agent 管理" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "AI Agent 中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/agents");
    expect(within(tabs).getByRole("link", { name: "模型管理" })).toHaveAttribute("href", "/agents/models");

    const table = await screen.findByRole("table", { name: "Agent 清單" });
    expect(screen.getByText(/Prompt 與工具權限由程式碼定義，要改請開 issue/)).toBeInTheDocument();
    for (const header of ["代碼", "名稱與工作", "模型", "Token 預算", "逾時（秒）", "重試", "狀態", "7 日成本"]) {
      expect(within(table).getByRole("columnheader", { name: header })).toBeInTheDocument();
    }
    const a01 = screen.getByTestId("agent-A01");
    expect(a01).toHaveTextContent("任務編排");
    expect(a01).toHaveTextContent("claude-sonnet-5-5");
    expect(a01).toHaveTextContent("200,000");
    expect(a01).toHaveTextContent("啟用中");
    expect(a01).toHaveTextContent("NT$34.50");
    expect(a01).toHaveTextContent("12 次");
    expect(screen.getByTestId("agent-A02")).toHaveTextContent("已停用");
    expect(screen.getByTestId("agent-A03")).toHaveTextContent("尚未實作");
    expect(screen.queryByRole("button", { name: /建立|新增/ })).not.toBeInTheDocument();
  });

  it("平台邏輯的 Agent 顯示標示與啟停說明，隱藏模型、預算、逾時、重試與設定入口", async () => {
    mockApi({
      "GET /api/v1/agents": listRoute([
        agent(),
        agent({
          id: "a-10",
          code: "A10",
          name: "Security Agent",
          description: "安全掃描閘門",
          platform_logic: true,
          model_name: "claude-sonnet-5-5",
          token_budget: 777777,
          timeout_seconds: 4321,
          max_retries: 7,
        }),
      ]),
    });
    render(<AgentsPage />);
    const row = await screen.findByTestId("agent-A10");
    expect(within(row).getByText("平台邏輯，不呼叫模型")).toBeInTheDocument();
    expect(row).toHaveTextContent("啟停狀態不影響流程（平台邏輯階段不看啟停）");
    expect(row).not.toHaveTextContent("claude-sonnet-5-5");
    expect(row).not.toHaveTextContent("777,777");
    expect(row).not.toHaveTextContent("4,321");
    expect(within(row).queryByRole("button", { name: "設定 A10" })).not.toBeInTheDocument();
    // 一般 Agent 不受影響
    expect(screen.getByTestId("agent-A01")).toHaveTextContent("claude-sonnet-5-5");
    expect(within(screen.getByTestId("agent-A01")).getByRole("button", { name: "設定 A01" })).toBeInTheDocument();
  });

  it("未實作的 Agent 設定與啟用鍵停用", async () => {
    mockApi({ "GET /api/v1/agents": listRoute() });
    render(<AgentsPage />);
    const row = await screen.findByTestId("agent-A03");
    expect(within(row).getByRole("button", { name: "設定 A03" })).toBeDisabled();
    expect(within(row).getByRole("button", { name: "啟用 A03" })).toBeDisabled();
    expect(within(screen.getByTestId("agent-A01")).getByRole("button", { name: "設定 A01" })).toBeEnabled();
  });

  it("Auditor 只讀：沒有操作欄", async () => {
    permissions = [...AUDITOR];
    mockApi({ "GET /api/v1/agents": listRoute() });
    render(<AgentsPage />);
    await screen.findByRole("table", { name: "Agent 清單" });
    expect(screen.queryByRole("columnheader", { name: "操作" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /設定|啟用|停用/ })).not.toBeInTheDocument();
  });

  it("沒有 agents.read 顯示無權限，也不呼叫 API", async () => {
    permissions = ["projects.read"];
    const { fn } = mockApi({});
    render(<AgentsPage />);
    expect(await screen.findByText("沒有權限檢視 Agent 管理")).toBeInTheDocument();
    expect(fn).not.toHaveBeenCalled();
  });

  it("開側欄改模型與數值，只送有變的欄位，儲存後重新載入", async () => {
    const user = userEvent.setup();
    let items = list();
    const { calls } = mockApi({
      "GET /api/v1/agents": () => ok(items, { total: 3, allowed_models: MODELS }),
      "PATCH /api/v1/agents/a-01": ({ body }) => {
        const patch = JSON.parse(body ?? "{}");
        items = items.map((a) => (a.code === "A01" ? { ...a, ...patch } : a));
        return ok(items[0]);
      },
    });
    render(<AgentsPage />);
    await user.click(await screen.findByRole("button", { name: "設定 A01" }));

    const panel = screen.getByRole("dialog");
    expect(within(panel).getByText(/Prompt 與工具權限由程式碼定義/)).toBeInTheDocument();
    const select = within(panel).getByLabelText("模型");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(MODELS);
    await user.selectOptions(select, "claude-opus-5-5");
    const budget = within(panel).getByLabelText("Token 預算");
    await user.clear(budget);
    await user.type(budget, "300000");
    await user.click(within(panel).getByRole("button", { name: "儲存" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const patch = calls.find((c) => c.method === "PATCH");
    expect(JSON.parse(patch?.body ?? "{}")).toEqual({ model_name: "claude-opus-5-5", token_budget: 300000 });
    expect(await screen.findByRole("status")).toHaveTextContent("已更新 A01 Orchestrator 的設定");
    await waitFor(() => expect(screen.getByTestId("agent-A01")).toHaveTextContent("300,000"));
  });

  it("儲存被後端拒絕（422）時留在側欄並顯示訊息", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/agents": listRoute(),
      "PATCH /api/v1/agents/a-01": () => fail(422, "VALIDATION_ERROR", "模型 x 不在允許清單內"),
    });
    render(<AgentsPage />);
    await user.click(await screen.findByRole("button", { name: "設定 A01" }));
    const panel = screen.getByRole("dialog");
    const timeout = within(panel).getByLabelText("逾時（秒）");
    await user.clear(timeout);
    await user.type(timeout, "900");
    await user.click(within(panel).getByRole("button", { name: "儲存" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent("模型 x 不在允許清單內");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("沒改任何欄位按儲存直接關閉，不送請求", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({ "GET /api/v1/agents": listRoute() });
    render(<AgentsPage />);
    await user.click(await screen.findByRole("button", { name: "設定 A01" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "儲存" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });

  it("停用與啟用：呼叫對應端點並更新狀態", async () => {
    const user = userEvent.setup();
    let items = list();
    const setStatus = (code: string, status: AgentItem["status"]) => {
      items = items.map((a) => (a.code === code ? { ...a, status } : a));
      return ok(items.find((a) => a.code === code));
    };
    const { calls } = mockApi({
      "GET /api/v1/agents": () => ok(items, { total: 3, allowed_models: MODELS }),
      "POST /api/v1/agents/a-01/disable": () => setStatus("A01", "disabled"),
      "POST /api/v1/agents/a-02/enable": () => setStatus("A02", "enabled"),
    });
    render(<AgentsPage />);
    await user.click(await screen.findByRole("button", { name: "停用 A01" }));
    await waitFor(() => expect(screen.getByTestId("agent-A01")).toHaveTextContent("已停用"));
    expect(screen.getByRole("status")).toHaveTextContent("已停用 A01 Orchestrator");

    await user.click(screen.getByRole("button", { name: "啟用 A02" }));
    await waitFor(() => expect(screen.getByTestId("agent-A02")).toHaveTextContent("啟用中"));
    expect(calls.map((c) => c.key)).toContain("POST /api/v1/agents/a-02/enable");
  });

  it("啟用失敗（409）顯示後端訊息", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/agents": listRoute(),
      "POST /api/v1/agents/a-02/enable": () => fail(409, "CONFLICT", "A02 尚未實作，不能啟用或調整設定"),
    });
    render(<AgentsPage />);
    await user.click(await screen.findByRole("button", { name: "啟用 A02" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A02 尚未實作");
  });

  it("載入失敗顯示錯誤", async () => {
    mockApi({ "GET /api/v1/agents": () => fail(500, "INTERNAL_ERROR", "伺服器錯誤") });
    render(<AgentsPage />);
    expect(await screen.findByText("無法載入 Agent")).toBeInTheDocument();
  });
});
