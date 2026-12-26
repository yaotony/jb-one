import type { BuildEventSummary } from "@jb-one/shared-types";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions } from "@/test/project-fixtures";
import { fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeMessage, makeSpec, makeTask } from "@/test/workspace-fixtures";
import { Workspace, type TaskViewer } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

const OWNER: TaskViewer = { id: "u-1", permissions: [] };
const T = "t-code";

/** 合約已確認、後端階段執行中的任務。 */
const runningTask = () =>
  makeTask(
    { id: T, status: "running", result: { contract_status: "confirmed" } },
    { status: "succeeded" },
    {
      architecture: { status: "succeeded", usage: { input_tokens: 1000, output_tokens: 500, cost_twd: 1.5 } },
      database: { status: "succeeded" },
      backend: { status: "running", usage: { input_tokens: 2000, output_tokens: 800, cost_twd: 3.25 } },
    },
  );

function setup(task = runningTask(), world: World = newWorld()) {
  world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: T })];
  world.tasks[T] = task;
  world.specs = [
    makeSpec({
      id: "s-contract",
      document_type: "service_contract",
      filename: "SERVICE_CONTRACT.md",
      source_task_id: `${T}-architecture`,
    }),
  ];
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

const stage = (name: string) => screen.getByTestId(`code-stage-${name}`);

const buildSummary = (over: Partial<BuildEventSummary> = {}): BuildEventSummary => ({
  build_id: "b-1",
  service_id: "s-1",
  service_name: "leave_api",
  application_id: "a-1",
  status: "queued",
  trigger: "agent",
  attempt: 1,
  git_branch: "feature/x",
  git_commit: "abcdef1234567",
  pr_number: 3,
  image_digest: null,
  duration_ms: null,
  error_code: null,
  error_message: null,
  failed_checks: [],
  ...over,
});

describe("工作區右欄：程式碼階段清單（P4-g）", () => {
  it("六個階段顯示 Agent、狀態、Token、成本，合約文件連結可開啟", async () => {
    setup();
    const list = await screen.findByRole("list", { name: "程式碼階段清單" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(6);
    expect(within(stage("architecture")).getByText("A03")).toBeInTheDocument();
    expect(within(stage("architecture")).getByText("已完成")).toBeInTheDocument();
    expect(stage("architecture")).toHaveTextContent("Token 1,000／500");
    expect(screen.getByTestId("code-stage-architecture-cost")).toHaveTextContent("NT$1.50");
    expect(within(stage("backend")).getByText("執行中")).toBeInTheDocument();
    expect(screen.getByTestId("code-stage-backend-tokens")).toHaveTextContent("Token 2,000／800");
    expect(within(stage("frontend")).getByText("排隊中")).toBeInTheDocument();
    expect(within(stage("architecture")).getByRole("button", { name: "合約文件" })).toBeInTheDocument();
  });

  it("skipped 階段顯示「不需要」", async () => {
    const task = makeTask(
      { id: T, status: "succeeded" },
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
    setup(task);
    await screen.findByTestId("code-stages");
    expect(within(stage("database")).getByText("不需要")).toBeInTheDocument();
    expect(within(stage("deployment")).getByText("不需要")).toBeInTheDocument();
  });

  it("usage.updated 讓該階段的 Token 與成本累加；pr.opened 出現 PR 連結", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");

    act(() =>
      source.emit(
        sse(
          "usage.updated",
          {
            task_id: `${T}-backend`,
            parent_task_id: T,
            stage: "backend",
            step: "generate",
            model: "claude-sonnet-5-5",
            input_tokens: 500,
            output_tokens: 200,
            cost_twd: 0.75,
            total_input_tokens: 3500,
            total_output_tokens: 1500,
            total_cost_twd: 5.5,
            budget_tokens: 300000,
            used_tokens: 5000,
          },
          `${T}-backend`,
        ),
      ),
    );
    await waitFor(() => expect(screen.getByTestId("code-stage-backend-tokens")).toHaveTextContent("Token 2,500／1,000"));
    expect(screen.getByTestId("code-stage-backend-cost")).toHaveTextContent("NT$4.00");

    act(() =>
      source.emit(
        sse(
          "pr.opened",
          {
            task_id: `${T}-backend`,
            parent_task_id: T,
            stage: "backend",
            service: "leave_api",
            pr_number: 3,
            pr_url: "http://gitea.local/acme/leave/pulls/3",
            branch: "ai/t-code/leave_api",
          },
          `${T}-backend`,
        ),
      ),
    );
    const link = await within(stage("backend")).findByRole("link", { name: "PR #3（leave_api）" });
    expect(link).toHaveAttribute("href", "http://gitea.local/acme/leave/pulls/3");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("build.* 事件更新建置連結與狀態；失敗時有通知，之後通過就消失", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    const buildTask = `${T}-build`;
    const emit = (type: "build.started" | "build.completed" | "build.failed", build: BuildEventSummary) =>
      act(() => source.emit(sse(type, { build }, buildTask)));

    emit("build.started", buildSummary({ status: "building" }));
    const link = await within(stage("build")).findByRole("link", { name: /建置詳情・leave_api 第 1 次（建置中）/ });
    expect(link).toHaveAttribute("href", "/projects/p-1/application?build=b-1&service=s-1");

    emit("build.failed", buildSummary({ status: "failed", error_code: "CHECKS_FAILED", error_message: "ruff 檢查未通過" }));
    const notices = await screen.findByTestId("code-notices");
    expect(notices).toHaveTextContent("建置失敗");
    expect(notices).toHaveTextContent("leave_api 第 1 次建置失敗：ruff 檢查未通過");
    expect(within(stage("build")).getByRole("link", { name: /（失敗）/ })).toBeInTheDocument();

    // 自動修正後的第二次建置通過：通知消失
    emit("build.completed", buildSummary({ build_id: "b-2", attempt: 2, status: "passed" }));
    await waitFor(() => expect(screen.queryByTestId("code-notices")).not.toBeInTheDocument());
    expect(within(stage("build")).getAllByRole("link")).toHaveLength(2);
  });

  it("手動建置事件（task_id 為 null）不影響工單", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    const manual = { ...sse("build.failed", { build: buildSummary({ status: "failed" }) }), task_id: null };
    act(() => source.emit(manual as { event_type: string }));
    expect(screen.queryByTestId("code-notices")).not.toBeInTheDocument();
  });

  it("階段失敗：顯示「需要人處理」與通知", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    const error = {
      code: "agent_error",
      message: "建置檢查連續 3 次沒有通過",
      stage: "backend",
      suggestion: null,
      detail_code: "CODE_CHECKS_FAILED",
    };
    act(() =>
      source.emit(
        sse(
          "stage.failed",
          {
            task_id: `${T}-backend`,
            parent_task_id: T,
            conversation_id: "c-1",
            stage: "backend",
            agent_code: "A06",
            name: "後端",
            order_index: 3,
            status: "failed",
            error,
          },
          `${T}-backend`,
        ),
      ),
    );
    await waitFor(() => expect(within(stage("backend")).getByText("需要人處理")).toBeInTheDocument());
    expect(screen.getByTestId("code-notices")).toHaveTextContent("需要人處理");
    expect(screen.getByTestId("code-notices")).toHaveTextContent("建置檢查連續 3 次沒有通過");
  });

  it("建置通過、待合併：父任務標示、建置階段與 PR、建置連結從任務結果還原", async () => {
    const task = makeTask(
      {
        id: T,
        status: "queued",
        result: {
          code_status: "awaiting_merge",
          held_stage: "deployment",
          pull_requests: [
            {
              service: "leave_api",
              kind: "api",
              pr_number: 3,
              pr_url: "http://gitea.local/acme/leave/pulls/3",
              branch: "ai/leave_api",
              build_id: "b-9",
              attempt: 2,
              commit: "abc",
            },
          ],
        },
      },
      { status: "succeeded" },
      {
        architecture: { status: "succeeded" },
        database: { status: "succeeded" },
        backend: { status: "succeeded" },
        frontend: { status: "succeeded" },
        build: { status: "succeeded" },
        deployment: { status: "queued" },
      },
    );
    setup(task);
    await screen.findByTestId("code-stages");
    expect(screen.getByTestId("task-progress")).toHaveTextContent("建置通過、待合併");
    expect(within(stage("build")).getByText("建置通過、待合併")).toBeInTheDocument();
    expect(within(stage("deployment")).getByText("待合併後部署")).toBeInTheDocument();
    expect(within(stage("backend")).getByRole("link", { name: "PR #3（leave_api）" })).toHaveAttribute(
      "href",
      "http://gitea.local/acme/leave/pulls/3",
    );
    expect(within(stage("build")).getByRole("link", { name: /建置詳情・leave_api 第 2 次/ })).toHaveAttribute(
      "href",
      "/projects/p-1/application?build=b-9",
    );
    // 待合併的任務不算進行中，也沒有失敗通知
    expect(screen.queryByTestId("code-notices")).not.toBeInTheDocument();
  });

  it("父任務 running → queued（建置通過、待合併）事件後重抓任務，右欄換成待合併", async () => {
    const { world, sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    world.tasks[T] = makeTask(
      { id: T, status: "queued", result: { code_status: "awaiting_merge", pull_requests: [] } },
      { status: "succeeded" },
      {
        architecture: { status: "succeeded" },
        database: { status: "succeeded" },
        backend: { status: "succeeded" },
        frontend: { status: "succeeded" },
        build: { status: "succeeded" },
        deployment: { status: "queued" },
      },
    );
    act(() =>
      source.emit(
        sse(
          "task.status",
          { task_id: T, parent_task_id: null, conversation_id: "c-1", stage: null, status: "queued", error: null },
          T,
        ),
      ),
    );
    await waitFor(() => expect(screen.getByTestId("task-progress")).toHaveTextContent("建置通過、待合併"));
    expect(within(stage("build")).getByText("建置通過、待合併")).toBeInTheDocument();
  });
});
