import { act, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions } from "@/test/project-fixtures";
import { EMPTY_QA_SUMMARY, makeQaSummary, withTesting } from "@/test/qa-fixtures";
import { fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeLegacyTask, makeMessage, makeTask } from "@/test/workspace-fixtures";
import { Workspace, type TaskViewer } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions: [] }, signOut: async () => {} }),
}));

const OWNER: TaskViewer = { id: "u-1", permissions: [] };
const T = "t-qa";
const TESTING = `${T}-testing`;

/** 程式碼階段都做完，測試階段依 `testing` 覆寫。 */
function qaTask(testing: Parameters<typeof withTesting>[1] = {}, status: "running" | "succeeded" | "failed" = "running") {
  const done = { status: "succeeded" as const };
  return withTesting(
    makeTask(
      { id: T, status, result: { contract_status: "confirmed" } },
      done,
      { architecture: done, database: done, backend: done, frontend: done, build: done, deployment: done },
    ),
    testing,
  );
}

function setup(task: ReturnType<typeof qaTask>, world: World = newWorld()) {
  world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: T })];
  world.tasks[T] = task;
  const sources = fakeEventSources();
  render(
    <Workspace
      projectId="p-1"
      viewer={OWNER}
      clientOptions={{ ...clientOptions(fakeBackend(world)), eventSource: sources.factory }}
    />,
  );
  return { world, sources };
}

async function connected(sources: ReturnType<typeof fakeEventSources>) {
  await waitFor(() => expect(sources.instances).toHaveLength(1));
  return sources.latest()!;
}

const card = () => screen.getByTestId("qa-stage");
const QA_URL = "/applications/a-1?tab=tests&run=qa-1";

describe("工作區：測試階段卡（P5-b1）", () => {
  it("通過：總結狀態、各類型通過／失敗數與「查看 QA 執行」連結", async () => {
    const summary = makeQaSummary({
      total: 8,
      passed: 8,
      failed: 0,
      by_type: {
        api: { total: 5, passed: 5, failed: 0, error: 0, skipped: 0 },
        permission: { total: 2, passed: 2, failed: 0, error: 0, skipped: 0 },
        unit: { total: 1, passed: 1, failed: 0, error: 0, skipped: 0 },
      },
      failed_cases: [],
    });
    setup(
      qaTask(
        {
          status: "succeeded",
          result: { qa_run_id: "qa-1", qa_status: "passed", qa_summary: summary, qa_url: QA_URL, app_version_id: "v-1", version: 1 },
        },
        "succeeded",
      ),
    );
    await screen.findByTestId("qa-stage");
    expect(within(card()).getByText("通過")).toBeInTheDocument();
    expect(card()).toHaveTextContent("通過 8／8");
    expect(screen.getByTestId("qa-type-api")).toHaveTextContent("API 通過 5 失敗 0");
    expect(screen.getByTestId("qa-type-permission")).toHaveTextContent("權限 通過 2 失敗 0");
    expect(screen.getByTestId("qa-type-unit")).toHaveTextContent("單元 通過 1 失敗 0");
    expect(screen.queryByTestId("qa-type-workflow")).not.toBeInTheDocument();
    expect(within(card()).getByRole("link", { name: "查看 QA 執行" })).toHaveAttribute("href", QA_URL);
    // 工單格子有第 8 格「測試」，不是佔位文字
    const cells = within(screen.getByRole("list", { name: "任務階段" })).getAllByRole("listitem");
    expect(cells).toHaveLength(8);
    expect(cells[7]).not.toHaveTextContent("Phase 5 起提供");
  });

  it("失敗：未通過、失敗數標示、失敗原因與建議", async () => {
    setup(
      qaTask(
        {
          status: "failed",
          error: { code: "qa_failed", message: "1 個 QA 案例沒有通過", stage: "testing" },
          result: { qa_run_id: "qa-1", qa_status: "failed", qa_summary: makeQaSummary(), qa_url: QA_URL, app_version_id: "v-1", version: 1 },
        },
        "failed",
      ),
    );
    await screen.findByTestId("qa-stage");
    expect(within(card()).getByText("未通過")).toBeInTheDocument();
    expect(card()).toHaveTextContent("通過 6／7・失敗 1");
    expect(screen.getByTestId("qa-type-api")).toHaveTextContent("API 通過 4 失敗 1");
    expect(screen.getByRole("alert")).toHaveTextContent("QA 測試沒有通過");
    expect(screen.getByTestId("failure-suggestion")).toHaveTextContent("不能申請發布");
  });

  it("環境錯誤（qa_error）：顯示環境異常與平台問題的建議", async () => {
    setup(
      qaTask(
        {
          status: "failed",
          error: { code: "qa_error", message: "QA 環境無法連線", stage: "testing" },
          result: {
            qa_run_id: "qa-1",
            qa_status: "error",
            qa_summary: EMPTY_QA_SUMMARY,
            qa_url: QA_URL,
            app_version_id: "v-1",
            version: 1,
          },
        },
        "failed",
      ),
    );
    await screen.findByTestId("qa-stage");
    expect(within(card()).getByText("環境異常")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("QA 環境無法使用");
    expect(screen.getByTestId("failure-suggestion")).toHaveTextContent("這是平台問題");
  });

  it("執行中：收到 qa.started、qa.case.completed 顯示進度，qa.completed 換成結果", async () => {
    const { sources } = setup(qaTask({ status: "running" }));
    const source = await connected(sources);
    await screen.findByTestId("task-progress");
    // 還沒有任何事件：執行中，沒有進度條
    await screen.findByTestId("qa-stage");
    expect(within(card()).getByText("執行中")).toBeInTheDocument();
    expect(screen.queryByTestId("qa-progress")).not.toBeInTheDocument();

    act(() =>
      source.emit(
        sse(
          "qa.started",
          { qa_run_id: "qa-1", application_id: "a-1", app_version_id: "v-1", version: 1, status: "running", task_id: TESTING },
          TESTING,
        ),
      ),
    );
    act(() =>
      source.emit(
        sse(
          "qa.case.completed",
          {
            qa_run_id: "qa-1",
            completed: 3,
            total: 7,
            results: [{ test_case_id: "tc-1", title: "建立需求單", type: "api", status: "passed" }],
          },
          TESTING,
        ),
      ),
    );
    expect(await screen.findByTestId("qa-progress")).toHaveTextContent("已完成 3/7 個案例");
    expect(screen.getByRole("progressbar", { name: "QA 進度" })).toHaveAttribute("value", "3");
    expect(within(card()).getByRole("link", { name: "查看 QA 執行" })).toHaveAttribute("href", QA_URL);

    act(() =>
      source.emit(
        sse(
          "qa.completed",
          {
            qa_run_id: "qa-1",
            application_id: "a-1",
            app_version_id: "v-1",
            version: 1,
            status: "failed",
            summary: makeQaSummary(),
            error_code: null,
          },
          TESTING,
        ),
      ),
    );
    await waitFor(() => expect(within(card()).getByText("未通過")).toBeInTheDocument());
    expect(screen.queryByTestId("qa-progress")).not.toBeInTheDocument();
    expect(screen.getByTestId("qa-type-api")).toHaveTextContent("API 通過 4 失敗 1");
  });

  it("舊任務樹：testing 仍是「Phase 5 起提供」佔位，沒有測試階段卡", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-old" })];
    world.tasks["t-old"] = makeLegacyTask({ id: "t-old", status: "succeeded" }, { status: "succeeded" });
    const sources = fakeEventSources();
    render(
      <Workspace
        projectId="p-1"
        viewer={OWNER}
        clientOptions={{ ...clientOptions(fakeBackend(world)), eventSource: sources.factory }}
      />,
    );
    await waitFor(() => expect(screen.getByRole("list", { name: "任務階段" })).toBeInTheDocument());
    const cell = within(screen.getByRole("list", { name: "任務階段" }))
      .getAllByRole("listitem")
      .find((c) => c.textContent?.includes("測試"))!;
    expect(cell).toHaveTextContent("Phase 5 起提供");
    expect(screen.queryByTestId("qa-stage")).not.toBeInTheDocument();
  });

  it("連結只接受平台自己的 QA 明細路徑", async () => {
    setup(
      qaTask(
        {
          status: "succeeded",
          result: {
            qa_run_id: "qa-1",
            qa_status: "passed",
            qa_summary: makeQaSummary({ failed: 0 }),
            qa_url: "https://evil.example.com/x",
            app_version_id: "v-1",
            version: 1,
          },
        },
        "succeeded",
      ),
    );
    await screen.findByTestId("qa-stage");
    expect(within(card()).queryByRole("link", { name: "查看 QA 執行" })).not.toBeInTheDocument();
  });
});
