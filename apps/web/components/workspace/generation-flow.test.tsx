import type { AgentTask, GenerationArtifact, SpecificationItem } from "@jb-one/shared-types";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions, makeProject } from "@/test/project-fixtures";
import { fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeGenerationTask, makeMessage, makeSpec } from "@/test/workspace-fixtures";
import { Workspace, type TaskViewer } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

const OWNER: TaskViewer = { id: "u-1", permissions: [] };
const OTHER: TaskViewer = { id: "u-9", permissions: [] };

const DOC_TYPES: [string, string][] = [
  ["prd", "PRD.md"],
  ["srs", "SRS.md"],
  ["user_stories", "USER_STORIES.md"],
  ["acceptance_criteria", "ACCEPTANCE_CRITERIA.md"],
  ["business_rules", "BUSINESS_RULES.md"],
  ["structured", "REQUIREMENTS.json"],
];

/** 六份需求文件；`confirmed` 為已確認的份數（由前面開始算）。 */
function gateSpecs(confirmed: number): SpecificationItem[] {
  return DOC_TYPES.map(([type, filename], index) =>
    makeSpec({
      id: `s-${type}`,
      document_type: type as SpecificationItem["document_type"],
      filename,
      version: 3,
      status: index < confirmed ? "confirmed" : "draft",
    }),
  );
}

function gateTask(overrides: Partial<AgentTask> = {}): AgentTask {
  return makeGenerationTask(
    {
      id: "t-g",
      status: "waiting_user",
      result: {
        waiting_reason: "confirm_documents",
        waiting_stage: "requirement",
        documents_version: 3,
        documents: DOC_TYPES.map(([type]) => ({ id: `s-${type}`, document_type: type, version: 3 })),
      },
      ...overrides,
    },
    { requirement: { status: "succeeded" } },
  );
}

function gateWorld(confirmed: number, project = makeProject()): World {
  const world = newWorld({ project });
  world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-g" })];
  world.tasks["t-g"] = gateTask();
  world.specs = gateSpecs(confirmed);
  return world;
}

function setup(world: World, viewer: TaskViewer = OWNER) {
  const sources = fakeEventSources();
  render(
    <Workspace
      projectId="p-1"
      viewer={viewer}
      clientOptions={{ ...clientOptions(fakeBackend(world)), eventSource: sources.factory }}
    />,
  );
  return { world, sources };
}

async function connected(sources: ReturnType<typeof fakeEventSources>) {
  await waitFor(() => expect(sources.instances).toHaveLength(1));
  return sources.latest()!;
}

const cells = () => within(screen.getByRole("list", { name: "任務階段" })).getAllByRole("listitem");
const startButton = () => screen.getByRole("button", { name: "開始生成應用" });

describe("確認文件閘門（#86）", () => {
  it("顯示「需求文件待確認」與進度；Metadata 階段註明「確認文件後開始」", async () => {
    setup(gateWorld(2));
    const gate = await screen.findByTestId("generation-gate");
    expect(within(gate).getByRole("heading", { name: "需求文件待確認" })).toBeInTheDocument();
    expect(within(gate).getByTestId("gate-progress")).toHaveTextContent("需求文件 v3：已確認 2/6");
    const list = within(gate).getByRole("list", { name: "待確認的需求文件" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(6);
    expect(within(list).getAllByText("已確認")).toHaveLength(2);
    expect(within(list).getAllByText("待確認")).toHaveLength(4);
    expect(gate).toHaveTextContent("要修改需求，直接在對話說明，AI 會產生新版文件");
    expect(screen.getByTestId("waiting-hint")).toHaveTextContent("需求文件等你確認");
    // 沒有「等待你的回覆」的問題區塊
    expect(screen.queryByTestId("waiting-user")).not.toBeInTheDocument();

    await waitFor(() => expect(cells()).toHaveLength(12));
    const byName = (name: string) => cells().find((c) => c.querySelector(".order-what")?.textContent === name)!;
    expect(byName("需求分析")).toHaveAttribute("data-stage", "done");
    for (const name of ["應用架構", "資料模型", "UI 生成", "流程", "產生版本與測試部署"]) {
      expect(byName(name)).toHaveTextContent("確認文件後開始");
    }
  });

  it("六份沒有全部確認：按鈕停用，旁邊用文字說明原因", async () => {
    setup(gateWorld(2));
    await screen.findByTestId("generation-gate");
    expect(startButton()).toBeDisabled();
    const reasons = screen.getByTestId("gate-reasons");
    expect(reasons).toHaveTextContent("請先確認 6 份需求文件（已確認 2/6）");
    expect(startButton()).toHaveAttribute("aria-describedby", "gate-reasons");
  });

  it("非專案 Owner 也不是任務發起人：即使六份都確認也不能按，說明原因", async () => {
    const world = gateWorld(6, makeProject({ my_role: "member", can_write: true }));
    setup(world, OTHER);
    await screen.findByTestId("generation-gate");
    expect(startButton()).toBeDisabled();
    expect(screen.getByTestId("gate-reasons")).toHaveTextContent("只有專案 Owner 或任務發起人可以開始生成");
    expect(screen.getByTestId("gate-reasons")).not.toHaveTextContent("請先確認");
  });

  it("任務發起人（非 Owner）六份都確認後可以開始生成", async () => {
    const world = gateWorld(6, makeProject({ my_role: "member", can_write: true }));
    setup(world, OWNER); // u-1 是任務 created_by
    await screen.findByTestId("generation-gate");
    expect(startButton()).toBeEnabled();
    expect(screen.queryByTestId("gate-reasons")).not.toBeInTheDocument();
  });

  it("「確認這一版文件」依序確認未確認的文件，完成後按鈕可按；按下呼叫 continue，閘門消失", async () => {
    const { world } = setup(gateWorld(2));
    await screen.findByTestId("generation-gate");
    expect(startButton()).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "確認這一版文件" }));
    await waitFor(() => expect(startButton()).toBeEnabled());
    const confirms = world.calls.filter((c) => c.method === "POST" && /\/specifications\/[^/]+\/confirm$/.test(c.path));
    expect(confirms.map((c) => c.path)).toEqual(
      DOC_TYPES.slice(2).map(([type]) => `/api/v1/specifications/s-${type}/confirm`),
    );
    expect(screen.getByTestId("gate-progress")).toHaveTextContent("已確認 6/6");
    expect(screen.queryByRole("button", { name: "確認這一版文件" })).not.toBeInTheDocument();

    await userEvent.click(startButton());
    await waitFor(() => expect(world.calls.some((c) => c.method === "POST" && c.path === "/api/v1/ai/tasks/t-g/continue")).toBe(true));
    await waitFor(() => expect(screen.queryByTestId("generation-gate")).not.toBeInTheDocument());
    expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "queued");
  });

  it("開始生成失敗：顯示原因，閘門還在", async () => {
    const world = gateWorld(6);
    world.continueError = { status: 409, code: "CONFLICT", message: "A04 Agent 目前停用，請聯絡資訊中心" };
    setup(world);
    await screen.findByTestId("generation-gate");
    await userEvent.click(startButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("A04 Agent 目前停用，請聯絡資訊中心");
    expect(screen.getByTestId("generation-gate")).toBeInTheDocument();
  });

  it("SSE：父任務轉 waiting_user＋confirm_documents 時重抓任務，閘門出現", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-g" })];
    world.tasks["t-g"] = makeGenerationTask({ id: "t-g", status: "running" }, { requirement: { status: "running" } });
    world.specs = gateSpecs(0);
    const { sources } = setup(world);
    const source = await connected(sources);
    await screen.findByTestId("task-progress");
    expect(screen.queryByTestId("generation-gate")).not.toBeInTheDocument();

    world.tasks["t-g"] = gateTask();
    act(() =>
      source.emit(
        sse(
          "task.status",
          {
            task_id: "t-g",
            parent_task_id: null,
            conversation_id: "c-1",
            stage: null,
            status: "waiting_user",
            error: null,
            waiting_reason: "confirm_documents",
          },
          "t-g",
        ),
      ),
    );
    expect(await screen.findByTestId("generation-gate")).toBeInTheDocument();
    expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "waiting_user");
  });
});

describe("SSE 事件後不用重新整理（#162）", () => {
  it("REQUIREMENTS.json 沒有 document.created：到閘門時重抓清單，確認後顯示 6/6", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-g" })];
    world.tasks["t-g"] = makeGenerationTask({ id: "t-g", status: "running" }, { requirement: { status: "running" } });
    const { sources } = setup(world);
    const source = await connected(sources);
    await screen.findByTestId("task-progress");

    // 文件在載入之後才產出；後端只推五份 Markdown 的 document.created
    world.specs = gateSpecs(0);
    world.tasks["t-g"] = gateTask();
    act(() => {
      for (const specification of world.specs.filter((s) => s.document_type !== "structured")) {
        source.emit(sse("document.created", { task_id: "t-g-r", parent_task_id: "t-g", specification }, "t-g-r"));
      }
      source.emit(
        sse(
          "task.status",
          {
            task_id: "t-g",
            parent_task_id: null,
            conversation_id: "c-1",
            stage: null,
            status: "waiting_user",
            error: null,
            waiting_reason: "confirm_documents",
          },
          "t-g",
        ),
      );
    });

    const gate = await screen.findByTestId("generation-gate");
    await waitFor(() => expect(within(gate).getByRole("button", { name: "REQUIREMENTS.json" })).toBeInTheDocument());
    await userEvent.click(within(gate).getByRole("button", { name: "確認這一版文件" }));
    await waitFor(() => expect(screen.getByTestId("gate-progress")).toHaveTextContent("已確認 6/6"));
    expect(startButton()).toBeEnabled();
  });

  it("清單裡沒有的文件確認後也算進已確認份數", async () => {
    const world = gateWorld(5);
    const all = world.specs;
    // 重抓清單時沒有 structured；確認端點仍認得它
    const backend = fakeBackend(world);
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input));
      world.specs = url.pathname.endsWith("/specifications") ? all.filter((s) => s.document_type !== "structured") : all;
      return backend(input, init);
    }) as typeof fetch;
    render(<Workspace projectId="p-1" viewer={OWNER} clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByTestId("generation-gate");
    expect(screen.getByTestId("gate-progress")).toHaveTextContent("已確認 5/6");

    await userEvent.click(screen.getByRole("button", { name: "確認這一版文件" }));
    await waitFor(() => expect(screen.getByTestId("gate-progress")).toHaveTextContent("已確認 6/6"));
  });

  it("automation 階段 stage.completed 帶 result：自動化流程草稿直接出現", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-a" })];
    const base = makeGenerationTask({ id: "t-a", status: "running" });
    const child: AgentTask = {
      ...base.children[0]!,
      id: "t-a-automation",
      stage: "automation",
      name: "自動化流程",
      agent_code: "A08",
      order_index: base.children.length,
      status: "running",
      result: null,
    };
    world.tasks["t-a"] = { ...base, children: [...base.children, child] };
    const { sources } = setup(world);
    const source = await connected(sources);
    await screen.findByTestId("task-progress");
    expect(screen.queryByTestId("automation-drafts")).not.toBeInTheDocument();

    act(() =>
      source.emit(
        sse(
          "stage.completed",
          {
            task_id: child.id,
            parent_task_id: "t-a",
            conversation_id: "c-1",
            stage: "automation",
            status: "succeeded",
            error: null,
            agent_code: "A08",
            name: "自動化流程",
            order_index: child.order_index,
            result: {
              summary: "產生 1 條流程",
              manual_inputs: [],
              flows: [
                {
                  id: "f-1",
                  key: "overdue_reminder",
                  name: "簽核逾期提醒",
                  trigger_event_type: "schedule.tick",
                  trigger_label: "排程",
                  cron: null,
                  summary: "寄出逾期清單",
                  manual_inputs: [],
                  connections: [],
                  version: 1,
                  change: "created",
                  status: "draft",
                },
              ],
            },
          },
          child.id,
        ),
      ),
    );
    expect(await screen.findByTestId("automation-flow-f-1")).toHaveTextContent("簽核逾期提醒");
  });
});

const ARTIFACTS: Record<string, GenerationArtifact> = {
  app_skeleton: {
    kind: "app_skeleton",
    title: "模組與選單",
    summary: "請假與簽核兩個模組",
    counts: { modules: 2, menu_items: 4, roles: 3, pages: 5 },
    items: [{ label: "請假模組", detail: "實體：請假單；頁面：請假列表" }],
    link: null,
  },
  data_model: {
    kind: "data_model",
    title: "資料模型",
    summary: "一個實體",
    counts: { entities: 1, fields: 12, permissions: 3 },
    items: [{ label: "請假單（leave_request）", detail: "12 個欄位、2 個參照、3 個索引" }],
    link: null,
  },
  ui: {
    kind: "pages",
    title: "頁面",
    summary: "列表與表單",
    counts: { list: 1, form: 1, detail: 1, dashboard: 0, dashboards: 0 },
    items: [{ label: "請假列表", detail: "列表 · leave_request" }],
    link: null,
  },
  workflow: {
    kind: "approvals",
    title: "簽核流程",
    summary: "兩關簽核",
    counts: { approvals: 1, states: 3, transitions: 2 },
    items: [{ label: "請假單（leave_request）", detail: "狀態：草稿 → 簽核中 → 已核准；2 個動作、2 關簽核" }],
    link: null,
  },
  app_release: {
    kind: "app_version",
    title: "應用版本",
    summary: "已部署 v1 到測試環境",
    counts: { version: 1 },
    items: [{ label: "應用架構", detail: "2 個模組" }],
    link: "/apps/leave_a1b2c3/test",
  },
};

function artifactEvent(stage: keyof typeof ARTIFACTS & string) {
  return sse(
    "artifact.created",
    {
      task_id: `t-r-${stage}`,
      parent_task_id: "t-r",
      conversation_id: "c-1",
      stage,
      agent_code: "A03",
      artifact: ARTIFACTS[stage]!,
    },
    `t-r-${stage}`,
  );
}

function runningWorld(): World {
  const world = newWorld();
  world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-r" })];
  world.tasks["t-r"] = makeGenerationTask(
    { id: "t-r", status: "running" },
    {
      requirement: { status: "succeeded" },
      app_skeleton: { status: "running" },
    },
  );
  return world;
}

describe("產出卡（#86）", () => {
  it("依序收到 artifact.created：每個 Metadata 階段多一張卡，可點開看明細", async () => {
    const world = runningWorld();
    const { sources } = setup(world);
    const source = await connected(sources);
    await screen.findByTestId("task-progress");
    expect(screen.queryByRole("list", { name: "生成產出卡" })).not.toBeInTheDocument();

    const stages = ["app_skeleton", "data_model", "ui", "workflow"];
    for (const [index, stage] of stages.entries()) {
      act(() => source.emit(artifactEvent(stage)));
      await waitFor(() => expect(screen.getAllByTestId(/^artifact-/)).toHaveLength(index + 1));
    }
    const cards = screen.getAllByTestId(/^artifact-/);
    expect(cards.map((c) => c.getAttribute("data-kind"))).toEqual(["app_skeleton", "data_model", "pages", "approvals"]);
    expect(cards[0]).toHaveTextContent("模組與選單");
    expect(cards[0]).toHaveTextContent("請假與簽核兩個模組");
    expect(cards[0]).toHaveTextContent("2 模組");
    expect(cards[0]).toHaveTextContent("3 角色");
    expect(cards[1]).toHaveTextContent("12 欄位");

    await userEvent.click(within(cards[1]!).getByRole("button", { name: "查看資料模型明細" }));
    const dialog = await screen.findByRole("dialog", { name: "資料模型" });
    expect(within(dialog).getByText("請假單（leave_request）")).toBeInTheDocument();
    expect(dialog).toHaveTextContent("12 個欄位、2 個參照、3 個索引");
    await userEvent.click(within(dialog).getByRole("button", { name: "關閉明細" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("app_release 完成後的版本卡有「開啟測試環境」連結；非 /apps/<code> 的連結不顯示", async () => {
    const { sources } = setup(runningWorld());
    const source = await connected(sources);
    await screen.findByTestId("task-progress");

    act(() => source.emit(artifactEvent("app_release")));
    const card = await screen.findByTestId("artifact-app_release");
    expect(card).toHaveTextContent("v1");
    const link = within(card).getByRole("link", { name: "開啟測試環境" });
    expect(link).toHaveAttribute("href", "/apps/leave_a1b2c3/test");

    act(() =>
      source.emit(
        sse(
          "artifact.created",
          {
            task_id: "t-r-workflow",
            parent_task_id: "t-r",
            conversation_id: "c-1",
            stage: "workflow",
            agent_code: "A08",
            artifact: { ...ARTIFACTS.workflow!, link: "https://evil.example.com/x" },
          },
          "t-r-workflow",
        ),
      ),
    );
    const other = await screen.findByTestId("artifact-workflow");
    expect(within(other).queryByRole("link")).not.toBeInTheDocument();
  });

  it("重新整理後從子任務 result.artifact 還原產出卡", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-d" })];
    world.tasks["t-d"] = makeGenerationTask(
      { id: "t-d", status: "queued" },
      {
        requirement: { status: "succeeded" },
        app_skeleton: { status: "succeeded", result: { artifact: ARTIFACTS.app_skeleton } },
        data_model: { status: "succeeded", result: { artifact: ARTIFACTS.data_model } },
      },
    );
    setup(world);
    expect(await screen.findByTestId("artifact-app_skeleton")).toBeInTheDocument();
    expect(screen.getByTestId("artifact-data_model")).toBeInTheDocument();
  });
});

describe("階段表與訊息連結（#86）", () => {
  it("沒有程式碼服務：後端、前端格子顯示「Metadata 應用不需要（沒有程式碼服務）」", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-s" })];
    world.tasks["t-s"] = makeGenerationTask(
      { id: "t-s", status: "succeeded" },
      {
        requirement: { status: "succeeded" },
        app_skeleton: { status: "succeeded" },
        data_model: { status: "succeeded" },
        ui: { status: "succeeded" },
        workflow: { status: "succeeded" },
        app_release: { status: "succeeded" },
        architecture: { status: "succeeded" },
        database: { status: "skipped" },
        backend: { status: "skipped" },
        frontend: { status: "skipped" },
        build: { status: "skipped" },
        deployment: { status: "skipped" },
      },
    );
    setup(world);
    await waitFor(() => expect(cells()).toHaveLength(12));
    const byName = (name: string) => cells().find((c) => c.querySelector(".order-what")?.textContent === name)!;
    expect(byName("後端")).toHaveTextContent("Metadata 應用不需要（沒有程式碼服務）");
    expect(byName("前端")).toHaveTextContent("Metadata 應用不需要（沒有程式碼服務）");
    expect(byName("後端")).toHaveAttribute("data-stage", "skipped");
    expect(byName("資料庫設計")).toHaveTextContent("不需要程式碼服務");
    expect(byName("資料庫設計")).not.toHaveTextContent("Metadata");
  });

  it("訊息裡的 /apps/<code>/test（以及舊的 /apps/<code>）變成站內連結，其他網址不自動連結", async () => {
    const world = newWorld();
    world.messages["c-1"] = [
      makeMessage({
        id: "m-a",
        role: "agent",
        agent_code: "A11",
        author: null,
        is_mine: false,
        content: "應用「請假系統」v1 已部署到測試環境。\n開啟測試環境：/apps/leave_a1b2c3/test\n舊訊息：/apps/old_app\n不是環境：/apps/leave_a1b2c3/testing 與 /apps/leave_a1b2c3/other\n參考 https://example.com/apps/other_app 與 www.example.com",
      }),
    ];
    setup(world);
    const link = await screen.findByRole("link", { name: "/apps/leave_a1b2c3/test" });
    expect(link).toHaveAttribute("href", "/apps/leave_a1b2c3/test");
    // 舊訊息的 /apps/<code> 仍可點（會連到正式環境）
    expect(screen.getByRole("link", { name: "/apps/old_app" })).toHaveAttribute("href", "/apps/old_app");
    expect(screen.queryByRole("link", { name: /testing|\/other/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /example\.com/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "/apps/other_app" })).not.toBeInTheDocument();
    expect(screen.getByText(/應用「請假系統」v1 已部署到測試環境。/)).toBeInTheDocument();
  });
});
