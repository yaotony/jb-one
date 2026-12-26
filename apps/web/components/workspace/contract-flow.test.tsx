import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ServiceContractDocument } from "@jb-one/shared-types";
import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions, makeProject } from "@/test/project-fixtures";
import { fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeLegacyTask, makeMessage, makeSpec, makeTask } from "@/test/workspace-fixtures";
import { Workspace, type TaskViewer } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

const OWNER: TaskViewer = { id: "u-1", permissions: [] };

const CONTRACT: ServiceContractDocument = {
  schema_version: 1,
  mode: "new",
  summary: "報表與外部 ERP 串接需要程式碼服務",
  dsl_scope: ["這些需求由 Application DSL 涵蓋：請假申請、簽核"],
  services: [
    {
      name: "workhour_report",
      kind: "api",
      change: "new",
      title: "工時統計",
      purpose: "彙總每週工時",
      rationale: "DSL 沒有跨表彙總運算",
      requirement_refs: ["FR-003"],
      endpoints: [{ method: "GET", path: "/reports/weekly", summary: "取得週報" }],
      routes: [],
      api_service: null,
      tables: [{ name: "weekly_hours", purpose: "每週工時彙總" }],
      required_secrets: ["ERP_API_KEY"],
    },
    {
      name: "report_page",
      kind: "page",
      change: "existing",
      title: "報表頁",
      purpose: "顯示週報",
      rationale: "需要自訂圖表",
      requirement_refs: [],
      endpoints: [],
      routes: [{ path: "/reports", title: "報表" }],
      api_service: "workhour_report",
      tables: [],
      required_secrets: [],
    },
  ],
  change_summary: "",
  open_questions: [],
};

const waitingTask = () =>
  makeTask(
    {
      id: "t-c",
      status: "waiting_user",
      result: {
        waiting_stage: "architecture",
        waiting_reason: "confirm_contract",
        contract_id: "s-contract",
        contract_version: 1,
        questions: [],
      },
    },
    { status: "succeeded" },
    {
      architecture: {
        status: "waiting_user",
        result: { waiting_reason: "confirm_contract", contract_id: "s-contract", contract_version: 1, services: 2 },
      },
    },
  );

function contractWorld(overrides: Partial<World> = {}): World {
  const world = newWorld(overrides);
  const spec = makeSpec({
    id: "s-contract",
    document_type: "service_contract",
    filename: "SERVICE_CONTRACT.md",
    source_task_id: "t-c-architecture",
  });
  world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-c" })];
  world.tasks["t-c"] = waitingTask();
  world.specs = [spec];
  world.specContents["s-contract"] = {
    ...spec,
    content: "# 服務合約\n\n兩個服務的詳細說明",
    structured: CONTRACT as unknown as Record<string, unknown>,
  };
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

const cells = () => within(screen.getByRole("list", { name: "任務階段" })).getAllByRole("listitem");

async function openContract() {
  await userEvent.click(await screen.findByRole("button", { name: "檢視合約" }));
  return screen.findByRole("dialog", { name: "SERVICE_CONTRACT.md" });
}

describe("右欄階段清單（P4-d）", () => {
  it("新的 7 個階段；skipped 顯示「不需要程式碼服務」", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-s" })];
    world.tasks["t-s"] = makeTask(
      { id: "t-s", status: "succeeded", result: { contract_status: "no_services" } },
      { status: "succeeded" },
      {
        architecture: { status: "succeeded" },
        database: { status: "skipped" },
        backend: { status: "skipped" },
        frontend: { status: "skipped" },
        build: { status: "skipped" },
        deployment: { status: "skipped" },
      },
    );
    setup(world);
    await waitFor(() => expect(cells()).toHaveLength(7));
    expect(cells().map((c) => c.querySelector(".order-what")?.textContent)).toEqual([
      "需求分析",
      "架構設計",
      "資料庫設計",
      "後端",
      "前端",
      "建置與檢查",
      "測試環境部署",
    ]);
    expect(cells()[2]).toHaveAttribute("data-stage", "skipped");
    expect(cells()[2]).toHaveTextContent("不需要程式碼服務");
    expect(cells()[1]).toHaveAttribute("data-stage", "done");
  });

  it("舊任務樹：ui／workflow 顯示「Phase 3 起提供」、testing／security 顯示「Phase 5 起提供」", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-old" })];
    world.tasks["t-old"] = makeLegacyTask({ id: "t-old", status: "succeeded" }, { status: "succeeded" });
    setup(world);
    await waitFor(() => expect(cells()).toHaveLength(10));
    const byName = (name: string) => cells().find((c) => c.textContent?.includes(name))!;
    expect(byName("UI 生成")).toHaveTextContent("Phase 3 起提供");
    expect(byName("流程")).toHaveTextContent("Phase 3 起提供");
    expect(byName("測試")).toHaveTextContent("Phase 5 起提供");
    expect(byName("安全檢查")).toHaveTextContent("Phase 5 起提供");
    expect(byName("架構設計")).toHaveTextContent("尚未提供");
  });
});

describe("服務合約待確認（P4-d）", () => {
  it("父任務 waiting_user＋confirm_contract：顯示待確認區塊與服務數量；Architect 細項依 architect 步驟", async () => {
    setup(contractWorld());
    const notice = await screen.findByTestId("waiting-contract");
    expect(within(notice).getByRole("heading", { name: "服務合約待確認" })).toBeInTheDocument();
    expect(notice).toHaveTextContent("AI 規劃了 2 個程式碼服務");
    expect(notice).toHaveTextContent("Owner 確認合約後才會進入程式碼階段");
    expect(notice).toHaveTextContent("要修改就在預覽裡填修改意見，或直接在對話輸入框回覆");
    expect(screen.queryByTestId("waiting-user")).not.toBeInTheDocument();
    const steps = within(screen.getByRole("list", { name: "目前階段細項" }));
    expect(steps.getByText("規劃服務合約").closest("li")).toHaveAttribute("data-state", "done");
    expect(steps.getByText("儲存合約與回覆摘要").closest("li")).toHaveAttribute("data-state", "done");
    // 合約列在產出文件
    expect(screen.getByRole("button", { name: /SERVICE_CONTRACT\.md/ })).toBeInTheDocument();
  });

  it("檢視合約：服務、端點、路由、資料表、憑證；Owner 確認後打 confirm、重抓任務，工單顯示合約已確認", async () => {
    const { world } = setup(contractWorld());
    const dialog = await openContract();

    expect(await within(dialog).findByTestId("contract-service-workhour_report")).toBeInTheDocument();
    expect(dialog).toHaveTextContent("報表與外部 ERP 串接需要程式碼服務");
    expect(dialog).toHaveTextContent("這些需求由 Application DSL 涵蓋：請假申請、簽核");
    const api = within(within(dialog).getByTestId("contract-service-workhour_report"));
    expect(api.getByText("api")).toBeInTheDocument();
    expect(api.getByText("新增")).toBeInTheDocument();
    expect(api.getByText(/DSL 沒有跨表彙總運算/)).toBeInTheDocument();
    expect(api.getByRole("table")).toHaveTextContent("GET/reports/weekly取得週報");
    expect(api.getByText("weekly_hours")).toBeInTheDocument();
    expect(api.getByText("ERP_API_KEY")).toBeInTheDocument();
    const page = within(within(dialog).getByTestId("contract-service-report_page"));
    expect(page.getByText("修改既有")).toBeInTheDocument();
    expect(page.getByText("/reports")).toBeInTheDocument();
    expect(page.getByText("workhour_report")).toBeInTheDocument();
    // 下面接 Markdown 說明
    expect(within(dialog).getByTestId("markdown-preview")).toHaveTextContent("兩個服務的詳細說明");

    // 伺服器端確認後的任務狀態
    world.tasks["t-c"] = makeTask(
      { id: "t-c", status: "queued", result: { contract_status: "confirmed", contract_id: "s-contract" } },
      { status: "succeeded" },
      { architecture: { status: "succeeded" } },
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "確認合約" }));
    await waitFor(() => expect(within(dialog).getByTestId("doc-status")).toHaveTextContent("已確認"));
    expect(world.calls).toContainEqual({ method: "POST", path: "/api/v1/specifications/s-contract/confirm", body: undefined });
    expect(within(dialog).queryByRole("button", { name: "確認合約" })).not.toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole("button", { name: "關閉預覽" }));
    await waitFor(() => expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "queued"));
    const progress = within(screen.getByTestId("task-progress"));
    expect(progress.getByText("合約已確認，等待程式碼生成")).toBeInTheDocument();
    expect(screen.queryByTestId("waiting-contract")).not.toBeInTheDocument();
    expect(cells()[1]).toHaveAttribute("data-stage", "done");
    for (const cell of cells().slice(2)) expect(cell).toHaveTextContent("等待程式碼生成（後續版本提供）");
  });

  it("非 Owner（member 且沒有 contracts.confirm）看不到確認合約；有 contracts.confirm 且可寫就看得到", async () => {
    const member = makeProject({ my_role: "member", can_write: true });
    setup(contractWorld({ project: member }), { id: "u-2", permissions: [] });
    const dialog = await openContract();
    await within(dialog).findByTestId("contract-service-workhour_report");
    expect(within(dialog).queryByRole("button", { name: /確認/ })).not.toBeInTheDocument();
  });

  it("有 contracts.confirm 權限且可寫入的成員看得到確認合約", async () => {
    setup(contractWorld({ project: makeProject({ my_role: "member", can_write: true }) }), {
      id: "u-2",
      permissions: ["contracts.confirm"],
    });
    const dialog = await openContract();
    expect(await within(dialog).findByRole("button", { name: "確認合約" })).toBeInTheDocument();
  });

  it("確認失敗時顯示後端訊息", async () => {
    const world = contractWorld();
    setup(world);
    const dialog = await openContract();
    await within(dialog).findByTestId("contract-service-workhour_report");
    world.specs = []; // 假後端找不到文件 → 404，訊息要顯示出來
    await userEvent.click(within(dialog).getByRole("button", { name: "確認合約" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("找不到這份文件");
  });

  it("修改意見：送出後打 POST messages 並帶 reply_to_task_id，訊息出現在中欄、預覽關閉", async () => {
    const { world } = setup(contractWorld());
    const dialog = await openContract();
    await within(dialog).findByTestId("contract-service-workhour_report");
    await userEvent.type(within(dialog).getByLabelText("修改意見"), "報表服務不需要，用 DSL 就好");
    await userEvent.click(within(dialog).getByRole("button", { name: "送出修改意見" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const call = world.calls.find((c) => c.method === "POST" && c.path === "/api/v1/conversations/c-1/messages");
    expect(call?.body).toEqual({
      content: "報表服務不需要，用 DSL 就好",
      attachment_ids: [],
      reply_to_task_id: "t-c",
    });
    expect(await screen.findByText("報表服務不需要，用 DSL 就好")).toBeInTheDocument();
  });

  it("合約已確認、等待程式碼生成：不算進行中，新訊息送 POST /ai/generate；預覽沒有修改意見輸入框", async () => {
    const world = contractWorld();
    world.tasks["t-c"] = makeTask(
      { id: "t-c", status: "queued", result: { contract_status: "confirmed", contract_id: "s-contract" } },
      { status: "succeeded" },
      { architecture: { status: "succeeded" } },
    );
    world.specs = [{ ...world.specs[0]!, status: "confirmed" }];
    setup(world);
    await waitFor(() => expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "queued"));

    // 產出文件裡打開合約：任務不在等它確認，不顯示修改意見
    await userEvent.click(await screen.findByRole("button", { name: /SERVICE_CONTRACT\.md/ }));
    const dialog = await screen.findByRole("dialog", { name: "SERVICE_CONTRACT.md" });
    await within(dialog).findByTestId("contract-service-workhour_report");
    expect(within(dialog).queryByLabelText("修改意見")).not.toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "關閉預覽" }));

    await userEvent.type(screen.getByLabelText("訊息內容"), "再加上加班費計算{Enter}");
    await waitFor(() =>
      expect(world.calls.find((c) => c.method === "POST" && c.path === "/api/v1/ai/generate")?.body).toEqual({
        project_id: "p-1",
        conversation_id: "c-1",
        request: "再加上加班費計算",
        attachment_ids: [],
      }),
    );
    expect(world.calls.some((c) => c.method === "POST" && c.path === "/api/v1/conversations/c-1/messages")).toBe(
      false,
    );
  });

  it("SSE：別人確認合約（父任務 waiting_user → queued）時重抓任務，工單顯示合約已確認", async () => {
    const { world, sources } = setup(contractWorld());
    expect(await screen.findByTestId("waiting-contract")).toBeInTheDocument();
    world.tasks["t-c"] = makeTask(
      { id: "t-c", status: "queued", result: { contract_status: "confirmed", contract_id: "s-contract" } },
      { status: "succeeded" },
      { architecture: { status: "succeeded" } },
    );
    act(() => {
      sources.latest()!.emit(
        sse(
          "task.status",
          {
            task_id: "t-c",
            parent_task_id: null,
            conversation_id: "c-1",
            stage: null,
            status: "queued",
            error: null,
            queue_position: null,
          },
          "t-c",
        ),
      );
    });
    await waitFor(() =>
      expect(within(screen.getByTestId("task-progress")).getByText("合約已確認，等待程式碼生成")).toBeInTheDocument(),
    );
    expect(world.calls.filter((c) => c.method === "GET" && c.path === "/api/v1/ai/tasks/t-c").length).toBeGreaterThan(1);
  });

  it("SSE：架構子任務 waiting_user 帶 waiting_reason／contract_id 就出現待確認區塊；合約不在清單時用 getSpecification 取", async () => {
    const world = contractWorld();
    world.specs = [];
    world.tasks["t-c"] = makeTask({ id: "t-c", status: "running" }, { status: "succeeded" }, {
      architecture: { status: "running" },
    });
    const { sources } = setup(world);
    await waitFor(() => expect(sources.instances).toHaveLength(1));
    await waitFor(() => expect(cells()[1]).toHaveAttribute("data-stage", "doing"));
    act(() => {
      sources.latest()!.emit(
        sse(
          "task.status",
          {
            task_id: "t-c-architecture",
            parent_task_id: "t-c",
            conversation_id: "c-1",
            stage: "architecture",
            status: "waiting_user",
            error: null,
            waiting_reason: "confirm_contract",
            contract_id: "s-contract",
          },
          "t-c-architecture",
        ),
      );
      sources.latest()!.emit(
        sse(
          "task.status",
          { task_id: "t-c", parent_task_id: null, conversation_id: "c-1", stage: null, status: "waiting_user", error: null },
          "t-c",
        ),
      );
    });
    expect(await screen.findByTestId("waiting-contract")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "檢視合約" }));
    const dialog = await screen.findByRole("dialog", { name: "SERVICE_CONTRACT.md" });
    expect(await within(dialog).findByTestId("contract-service-workhour_report")).toBeInTheDocument();
    expect(world.calls.some((c) => c.method === "GET" && c.path === "/api/v1/specifications/s-contract")).toBe(true);
  });

  it("沒有服務的合約：顯示全部由 DSL 涵蓋", async () => {
    const world = contractWorld();
    world.specContents["s-contract"] = {
      ...world.specContents["s-contract"]!,
      structured: { ...CONTRACT, services: [] } as unknown as Record<string, unknown>,
    };
    setup(world);
    const dialog = await openContract();
    expect(await within(dialog).findByText("全部需求由 Application DSL 涵蓋，不需要程式碼服務")).toBeInTheDocument();
  });
});
