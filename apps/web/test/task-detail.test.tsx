import type { AgentTask, TaskExecution, TaskListItem } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import TaskDetailPage from "@/app/agents/tasks/[id]/page";
import { TaskDetail, describeLogEntry } from "@/components/agents/task-detail";

import { fail, mockApi, ok } from "./admin-helpers";

vi.mock("next/navigation", () => ({ usePathname: () => "/agents/tasks/t-1" }));

let permissions: string[] = [];
let userId = "u-admin";
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: userId, permissions }, signOut: async () => {} }),
}));

const IT_ADMIN = ["agents.read", "agents.manage", "ai.usage.read", "ai.tasks.manage"];
const AUDITOR = ["agents.read", "ai.usage.read"];

const head = (over: Partial<TaskListItem> = {}): TaskListItem => ({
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
  status: "running",
  error: null,
  cancel_requested: false,
  retry_count: 0,
  max_retries: 2,
  queue_position: null,
  created_at: "2026-12-20T01:00:00Z",
  started_at: "2026-12-20T01:00:05Z",
  completed_at: null,
  input_tokens: 1200,
  output_tokens: 3400,
  cost_twd: 1.25,
  ...over,
});

const usage = { input_tokens: 1200, output_tokens: 3400, cost_twd: 1.25 };
const zero = { input_tokens: 0, output_tokens: 0, cost_twd: 0 };

const task = (over: Partial<AgentTask> = {}): AgentTask => ({
  id: "t-1",
  project_id: "p-1",
  conversation_id: "c-1",
  parent_task_id: null,
  agent_code: "A01",
  task_type: "generate",
  stage: null,
  name: "AI 生成",
  order_index: 0,
  implemented: true,
  status: "running",
  error: null,
  result: null,
  budget_tokens: 100000,
  timeout_seconds: 600,
  max_retries: 2,
  retry_count: 0,
  cancel_requested: false,
  created_by: "u-1",
  created_at: "2026-12-20T01:00:00Z",
  started_at: "2026-12-20T01:00:05Z",
  completed_at: null,
  usage,
  last_event_id: 9,
  children: [
    {
      id: "t-1a",
      project_id: "p-1",
      conversation_id: "c-1",
      parent_task_id: "t-1",
      agent_code: "A02",
      task_type: "requirement",
      stage: "requirement",
      name: "需求分析",
      order_index: 1,
      implemented: true,
      status: "running",
      error: null,
      result: null,
      budget_tokens: 50000,
      timeout_seconds: 300,
      max_retries: 0,
      retry_count: 0,
      cancel_requested: false,
      created_by: "u-1",
      created_at: "2026-12-20T01:00:00Z",
      started_at: "2026-12-20T01:00:05Z",
      completed_at: null,
      usage,
      children: [],
      last_event_id: null,
    },
    {
      id: "t-1b",
      project_id: "p-1",
      conversation_id: "c-1",
      parent_task_id: "t-1",
      agent_code: "A04",
      task_type: "ui",
      stage: "ui",
      name: "UI 生成",
      order_index: 2,
      implemented: false,
      status: "not_implemented",
      error: null,
      result: null,
      budget_tokens: 50000,
      timeout_seconds: 300,
      max_retries: 0,
      retry_count: 0,
      cancel_requested: false,
      created_by: "u-1",
      created_at: "2026-12-20T01:00:00Z",
      started_at: null,
      completed_at: null,
      usage: zero,
      children: [],
      last_event_id: null,
    },
  ],
  ...over,
});

const LOG: Record<string, unknown>[] = [
  { at: "2026-12-20T01:00:05Z", type: "status", status: "running", stage: "requirement" },
  { at: "2026-12-20T01:00:06Z", type: "step", step: "context", status: "started" },
  {
    at: "2026-12-20T01:00:09Z",
    type: "llm_call",
    step: "generate",
    model: "claude-sonnet-5-5",
    input_tokens: 1200,
    output_tokens: 3400,
    cost_twd: 1.25,
    latency_ms: 1800,
  },
  { at: "2026-12-20T01:00:10Z", type: "warning", step: "generate", attempt: 1, reason: "模型沒有呼叫 submit_requirements" },
  { at: "2026-12-20T01:00:11Z", type: "llm_error", step: "generate", code: "AI_PROVIDER_UNAVAILABLE", message: "供應商暫時無法使用" },
  { at: "2026-12-20T01:00:12Z", type: "tool", tool: "read_attachment_text" },
];

const execution = (over: Partial<TaskExecution> = {}): TaskExecution => ({
  id: "x-1",
  task_id: "t-1a",
  stage: "requirement",
  agent_code: "A02",
  attempt: 1,
  model_name: "claude-sonnet-5-5",
  token_input: 1200,
  token_output: 3400,
  cost_twd: 1.25,
  engine_version: "abc1234",
  status: "running",
  log: LOG,
  knowledge: [],
  started_at: "2026-12-20T01:00:05Z",
  completed_at: null,
  ...over,
});

function routes(state: { head: TaskListItem; tree: AgentTask; executions: TaskExecution[] }, extra: Record<string, () => Response> = {}) {
  return {
    "GET /api/v1/ai/tasks/t-1/overview": () => ok(state.head),
    "GET /api/v1/ai/tasks/t-1": () => ok(state.tree),
    "GET /api/v1/ai/tasks/t-1/logs": () => ok(state.executions),
    ...extra,
  };
}

describe("任務明細頁 /agents/tasks/[id]", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
    userId = "u-admin";
  });

  it("A12 診斷任務：沒有專案也能顯示表頭，並連回異常紀錄", async () => {
    mockApi(
      routes({
        head: head({ project_id: null, project_name: null, incident_id: "inc-7", agent_code: "A12" }),
        tree: task({ project_id: null, conversation_id: null, agent_code: "A12", task_type: "diagnose", children: [] }),
        executions: [],
      }),
    );
    render(<TaskDetail taskId="t-1" />);
    const headBox = await screen.findByTestId("task-head");
    expect(headBox).toHaveTextContent("維運診斷");
    expect(within(headBox).getByRole("link", { name: "回到異常紀錄" })).toHaveAttribute("href", "/ops/incidents/inc-7");
  });

  it("表頭、任務樹（父＋子階段）、engine 版本與執行摘要", async () => {
    mockApi(routes({ head: head(), tree: task(), executions: [execution()] }));
    render(<TaskDetail taskId="t-1" />);

    const headBox = await screen.findByTestId("task-head");
    expect(headBox).toHaveTextContent("設備管理專案");
    expect(headBox).toHaveTextContent("王小明");
    expect(headBox).toHaveTextContent("E0001");
    expect(headBox).toHaveTextContent("輸入 1,200／輸出 3,400");
    expect(headBox).toHaveTextContent("NT$1.25");
    expect(headBox).toHaveTextContent("0 / 2");

    const tree = screen.getByRole("list", { name: "任務樹" });
    expect(within(tree).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByTestId("tree-t-1")).toHaveTextContent("A01");
    expect(screen.getByTestId("tree-t-1a")).toHaveTextContent("需求分析");
    expect(screen.getByTestId("tree-t-1a")).toHaveTextContent("執行中");
    expect(screen.getByTestId("tree-t-1b")).toHaveTextContent("Phase 3 起提供");

    const run = await screen.findByTestId("execution-x-1");
    expect(run).toHaveTextContent("engine abc1234");
    expect(run).toHaveTextContent("claude-sonnet-5-5");
    expect(run).toHaveTextContent("第 1 次");
  });

  it("日誌預設收合；展開後依 type 分色，llm_call 顯示模型／Token／成本／延遲", async () => {
    const user = userEvent.setup();
    mockApi(routes({ head: head(), tree: task(), executions: [execution()] }));
    render(<TaskDetail taskId="t-1" />);
    const run = await screen.findByTestId("execution-x-1");
    expect(within(run).queryByRole("list", { name: "執行日誌" })).not.toBeInTheDocument();

    const toggle = within(run).getByRole("button", { name: "展開日誌（6）" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);

    const list = within(run).getByRole("list", { name: "執行日誌" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows.map((row) => row.getAttribute("data-type"))).toEqual([
      "status",
      "step",
      "llm_call",
      "warning",
      "llm_error",
      "tool",
    ]);
    const tone = (row: HTMLElement) => row.querySelector("[data-slot=pill]")?.getAttribute("data-tone");
    expect(rows.map(tone)).toEqual(["info", "gray", "ok", "warn", "bad", "info"]);
    expect(rows[2]).toHaveTextContent("generate：claude-sonnet-5-5｜輸入 1,200／輸出 3,400 Token｜NT$1.25｜1,800 ms");
    expect(rows[3]).toHaveTextContent("警告");
    expect(rows[3]).toHaveTextContent("模型沒有呼叫 submit_requirements");
    expect(rows[4]).toHaveTextContent("AI_PROVIDER_UNAVAILABLE 供應商暫時無法使用");
    expect(rows[5]).toHaveTextContent("read_attachment_text");

    await user.click(within(run).getByRole("button", { name: "收合日誌" }));
    expect(within(run).queryByRole("list", { name: "執行日誌" })).not.toBeInTheDocument();
  });

  it("顯示 Agent 檢索的知識文件（標題、分數）；有 knowledge.manage 才有連結（#64）", async () => {
    const hits = [
      { document_id: "k-1", chunk_id: "ch-1", title: "差旅規定", score: 0.8123 },
      { document_id: "k-2", chunk_id: "ch-2", title: "設備借用辦法", score: 0.31 },
    ];
    const log = [
      ...LOG,
      { at: "2026-12-20T01:00:08Z", type: "tool", tool: "knowledge_search", hit_count: 2, hits },
    ];
    mockApi(routes({ head: head(), tree: task(), executions: [execution({ log, knowledge: hits })] }));
    const { unmount } = render(<TaskDetail taskId="t-1" />);
    const box = await screen.findByTestId("knowledge-hits");
    expect(within(box).getByRole("heading", { name: "檢索的知識文件" })).toBeInTheDocument();
    const items = within(box).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("差旅規定");
    expect(items[0]).toHaveTextContent("分數 0.812");
    expect(items[0]).toHaveTextContent("k-1");
    expect(items[1]).toHaveTextContent("設備借用辦法");
    expect(within(box).queryByRole("link")).toBeNull();
    unmount();

    permissions = [...IT_ADMIN, "knowledge.manage"];
    mockApi(routes({ head: head(), tree: task(), executions: [execution({ log, knowledge: hits })] }));
    render(<TaskDetail taskId="t-1" />);
    const link = await screen.findByRole("link", { name: "差旅規定" });
    expect(link).toHaveAttribute("href", "/settings/knowledge?document=k-1");
    expect(within(screen.getByTestId("knowledge-hits")).getAllByRole("link")).toHaveLength(2);
  });

  it("沒有檢索到文件時不顯示清單；knowledge_search 日誌摘要顯示命中段落數", async () => {
    mockApi(routes({ head: head(), tree: task(), executions: [execution()] }));
    render(<TaskDetail taskId="t-1" />);
    await screen.findByTestId("execution-x-1");
    expect(screen.queryByTestId("knowledge-hits")).toBeNull();
    expect(describeLogEntry({ type: "tool", tool: "knowledge_search", hits: [{}, {}, {}] })).toBe(
      "knowledge_search：命中 3 個段落",
    );
    expect(describeLogEntry({ type: "tool", tool: "knowledge_search", hits: [] })).toBe("knowledge_search：命中 0 個段落");
  });

  it("describeLogEntry：寫入自動化流程草稿", () => {
    expect(
      describeLogEntry({
        type: "tool",
        tool: "save_automation_drafts",
        flows: [
          { name: "簽核逾期提醒", version: 1, change: "created" },
          { name: "結案通知", version: 2, change: "updated" },
          { name: "月報", version: 3, change: "unchanged" },
        ],
      }),
    ).toBe("寫入自動化流程草稿：簽核逾期提醒（新增 v1）、結案通知（新版本 v2）、月報（未變更 v3）");
  });

  it("describeLogEntry：未知 type 原樣顯示，缺欄位不會壞", () => {
    expect(describeLogEntry({ type: "mystery", foo: 1 })).toBe('{"type":"mystery","foo":1}');
    expect(describeLogEntry({ type: "llm_call" })).toContain("未知模型");
    expect(describeLogEntry({ type: "step", step: "vision", status: "completed" })).toBe("vision 完成");
    expect(describeLogEntry({ type: "status", status: "failed", stage: "requirement", error: { message: "逾時" } })).toBe(
      "failed（requirement）：逾時",
    );
  });

  it("沒有執行紀錄：說明原因而不是空白", async () => {
    mockApi(routes({ head: head({ status: "queued", queue_position: 1 }), tree: task({ status: "queued", result: { queue_position: 1 } }), executions: [] }));
    render(<TaskDetail taskId="t-1" />);
    expect(await screen.findByText(/還沒有任何執行紀錄/)).toBeInTheDocument();
    expect(screen.getByTestId("task-head")).toHaveTextContent("第 1 位");
  });

  it("失敗任務：原因、建議、原始代碼與重新執行", async () => {
    const error = { code: "timeout", message: "需求分析超過 300 秒", stage: "requirement", suggestion: null, detail_code: "AI_TASK_TIMEOUT" };
    mockApi(
      routes({
        head: head({ status: "failed", error }),
        tree: task({ status: "failed", error }),
        executions: [execution({ status: "failed" })],
      }),
    );
    render(<TaskDetail taskId="t-1" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("模型逾時");
    expect(alert).toHaveTextContent("需求分析超過 300 秒");
    expect(screen.getByText("AI_TASK_TIMEOUT")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重新執行" })).toBeEnabled();
  });

  it("IT Admin 可取消：呼叫 cancel 後重新載入", async () => {
    const user = userEvent.setup();
    let cancelled = false;
    const { calls } = mockApi({
      "GET /api/v1/ai/tasks/t-1/overview": () => ok(head({ status: cancelled ? "cancelled" : "running" })),
      "GET /api/v1/ai/tasks/t-1": () => ok(task({ status: cancelled ? "cancelled" : "running" })),
      "GET /api/v1/ai/tasks/t-1/logs": () => ok([execution()]),
      "POST /api/v1/ai/tasks/t-1/cancel": () => {
        cancelled = true;
        return ok(task({ status: "cancelled" }), {}, 202);
      },
    });
    render(<TaskDetail taskId="t-1" />);
    await user.click(await screen.findByRole("button", { name: "取消任務" }));
    await waitFor(() => expect(calls.some((c) => c.key === "POST /api/v1/ai/tasks/t-1/cancel")).toBe(true));
    await waitFor(() => expect(screen.getByTestId("task-head")).toHaveTextContent("已取消"));
    expect(screen.queryByRole("button", { name: "取消任務" })).not.toBeInTheDocument();
  });

  it("IT Admin 可人工接管；失敗時顯示後端訊息", async () => {
    const user = userEvent.setup();
    mockApi({
      ...routes({ head: head(), tree: task(), executions: [] }),
      "POST /api/v1/ai/tasks/t-1/handover": () => fail(409, "CONFLICT", "任務已結束，不能接管"),
    });
    render(<TaskDetail taskId="t-1" />);
    await user.click(await screen.findByRole("button", { name: "人工接管" }));
    expect(await screen.findByText("任務已結束，不能接管")).toBeInTheDocument();
  });

  it("Auditor（agents.read）唯讀：沒有取消、接管、重新執行", async () => {
    permissions = [...AUDITOR];
    userId = "u-auditor";
    mockApi(routes({ head: head(), tree: task(), executions: [execution()] }));
    render(<TaskDetail taskId="t-1" />);
    await screen.findByTestId("task-head");
    expect(screen.queryByRole("button", { name: /取消任務|人工接管|重新執行/ })).not.toBeInTheDocument();
  });

  it("沒有權限：顯示無權限，不呼叫 API", async () => {
    permissions = ["projects.read"];
    const { fn } = mockApi({});
    render(<TaskDetail taskId="t-1" />);
    expect(await screen.findByText("沒有權限檢視任務明細")).toBeInTheDocument();
    expect(fn).not.toHaveBeenCalled();
  });

  it("找不到任務：顯示錯誤與回列表連結", async () => {
    mockApi({
      "GET /api/v1/ai/tasks/t-1/overview": () => fail(404, "NOT_FOUND", "找不到這個任務"),
      "GET /api/v1/ai/tasks/t-1": () => fail(404, "NOT_FOUND", "找不到這個任務"),
      "GET /api/v1/ai/tasks/t-1/logs": () => fail(404, "NOT_FOUND", "找不到這個任務"),
    });
    render(<TaskDetail taskId="t-1" />);
    expect(await screen.findByText("無法載入任務")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "← 回任務列表" })).toHaveAttribute("href", "/agents/tasks");
  });

  it("日誌載入失敗不影響表頭與任務樹", async () => {
    mockApi(routes({ head: head(), tree: task(), executions: [] }, { "GET /api/v1/ai/tasks/t-1/logs": () => fail(403, "FORBIDDEN", "只有任務的發起人或資訊中心可以查看執行日誌") }));
    render(<TaskDetail taskId="t-1" />);
    expect(await screen.findByText("無法載入執行日誌")).toBeInTheDocument();
    expect(screen.getByTestId("task-head")).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "任務樹" })).toBeInTheDocument();
  });

  it("頁面：標題、分頁高亮「任務管理」", async () => {
    mockApi(routes({ head: head(), tree: task(), executions: [] }));
    render(await TaskDetailPage({ params: Promise.resolve({ id: "t-1" }) }));
    expect(screen.getByRole("heading", { level: 1, name: "任務明細" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "AI Agent 中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveTextContent("任務管理");
    await screen.findByTestId("task-head");
  });
});
