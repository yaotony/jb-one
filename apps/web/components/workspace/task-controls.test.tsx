import type { AgentTask } from "@jb-one/shared-types";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions } from "@/test/project-fixtures";
import { fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeMessage, makeTask } from "@/test/workspace-fixtures";
import { Workspace, type TaskViewer } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

const OWNER: TaskViewer = { id: "u-1", permissions: ["conversations.read", "conversations.write"] };
const COLLEAGUE: TaskViewer = { id: "u-2", permissions: ["conversations.read", "conversations.write"] };
const IT_ADMIN: TaskViewer = { id: "u-9", permissions: ["conversations.read", "ai.tasks.manage"] };

/** 對話 c-1 最新一則訊息帶 task t-1（重新整理後由它還原右欄）。 */
function setup(task: AgentTask, viewer: TaskViewer | null, tweak?: (world: World) => void) {
  const world = newWorld();
  world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: task.id })];
  world.tasks[task.id] = task;
  tweak?.(world);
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

const progress = async () => screen.findByTestId("task-progress");
const actionCalls = (world: World) =>
  world.calls.filter((c) => c.method === "POST" && /\/ai\/tasks\/[^/]+\/(cancel|retry|handover)$/.test(c.path)).map((c) => c.path);

describe("任務控制按鈕（#29）", () => {
  it("發起人取消執行中的任務：按下後顯示正在取消，SSE 推 cancelled 後按鈕消失", async () => {
    const { world, sources } = setup(makeTask({ id: "t-1", status: "running" }, { status: "running" }), OWNER);
    await progress();
    expect(screen.queryByRole("button", { name: "人工接管" })).not.toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "取消任務" }));
    expect(actionCalls(world)).toEqual(["/api/v1/ai/tasks/t-1/cancel"]);
    expect(await screen.findByRole("button", { name: "正在取消…" })).toBeDisabled();

    await waitFor(() => expect(sources.instances).toHaveLength(1));
    act(() => {
      sources.latest()!.emit(
        sse("task.status", { task_id: "t-1", parent_task_id: null, conversation_id: "c-1", stage: null, status: "cancelled", error: null }, "t-1"),
      );
    });
    expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "cancelled");
    expect(screen.queryByRole("group", { name: "任務操作" })).not.toBeInTheDocument();
  });

  it("不是發起人、也沒有 ai.tasks.manage：看不到任何操作按鈕", async () => {
    setup(makeTask({ id: "t-1", status: "running" }, { status: "running" }), COLLEAGUE);
    await progress();
    expect(screen.queryByRole("group", { name: "任務操作" })).not.toBeInTheDocument();
  });

  it("IT Admin：別人的任務也能取消與人工接管", async () => {
    const { world } = setup(makeTask({ id: "t-1", status: "running" }, { status: "running" }), IT_ADMIN);
    await progress();
    const group = await screen.findByRole("group", { name: "任務操作" });
    expect(within(group).getByRole("button", { name: "取消任務" })).toBeEnabled();
    await userEvent.click(within(group).getByRole("button", { name: "人工接管" }));
    await waitFor(() => expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "handed_over"));
    expect(actionCalls(world)).toEqual(["/api/v1/ai/tasks/t-1/handover"]);
  });

  it("失敗：顯示原因標題、說明與建議；重新執行後回到排隊", async () => {
    const error = {
      code: "budget_exceeded",
      message: "需求分析已用 4600 Token，超過預算 1000，任務停止",
      stage: "requirement",
      suggestion: "需求內容太多或來回修正太多次。請把需求拆小後重新送出；需要更多預算請聯絡資訊中心。",
      detail_code: "AI_BUDGET_EXCEEDED",
    };
    const { world } = setup(makeTask({ id: "t-1", status: "failed", error }, { status: "failed", error }), OWNER);
    const alert = within(await screen.findByRole("alert"));
    expect(alert.getByText("Token 預算用完")).toBeInTheDocument();
    expect(alert.getByText(error.message)).toBeInTheDocument();
    expect(screen.getByTestId("failure-suggestion")).toHaveTextContent("請把需求拆小後重新送出");
    expect(screen.queryByRole("button", { name: "取消任務" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "重新執行" }));
    await waitFor(() => expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "queued"));
    expect(actionCalls(world)).toEqual(["/api/v1/ai/tasks/t-1/retry"]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("後端沒給 suggestion 時用對照表的建議", async () => {
    const error = { code: "timeout", message: "需求分析超過 900 秒沒有完成，已停止", stage: "requirement" };
    setup(makeTask({ id: "t-1", status: "failed", error }, { status: "failed", error }), OWNER);
    expect(await screen.findByText("模型逾時")).toBeInTheDocument();
    expect(screen.getByTestId("failure-suggestion")).toHaveTextContent("請按「重新執行」");
  });

  it("重新執行已達上限：按鈕停用並說明", async () => {
    const error = { code: "provider_unavailable", message: "需求分析失敗：模型供應商暫時無法使用", stage: "requirement" };
    setup(makeTask({ id: "t-1", status: "failed", error, retry_count: 2, max_retries: 2 }, { status: "failed" }), OWNER);
    const button = await screen.findByRole("button", { name: "重新執行" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription(/已重新執行 2 次，達到上限 2 次/);
  });

  it("操作失敗時顯示後端訊息", async () => {
    const error = { code: "provider_unavailable", message: "需求分析失敗", stage: "requirement" };
    setup(makeTask({ id: "t-1", status: "failed", error }, { status: "failed" }), OWNER, (world) => {
      world.taskActionError = { status: 409, code: "AI_RETRY_LIMIT_REACHED", message: "這個任務已重新執行 2 次，達到上限 2 次" };
    });
    await userEvent.click(await screen.findByRole("button", { name: "重新執行" }));
    expect(await screen.findByRole("status")).toHaveTextContent("達到上限 2 次");
  });

  it("排隊中：顯示「排隊中（第 N 位）」，SSE 更新位置，開始執行後移除", async () => {
    const { sources } = setup(makeTask({ id: "t-1", status: "queued", result: { queue_position: 3 } }), OWNER);
    await progress();
    expect(screen.getByText("排隊中（第 3 位）")).toBeInTheDocument();
    expect(screen.getByTestId("queue-position")).toHaveTextContent("前面的任務完成後會自動開始");
    await waitFor(() => expect(sources.instances).toHaveLength(1));
    const base = { task_id: "t-1", parent_task_id: null, conversation_id: "c-1", stage: null, error: null };
    act(() => sources.latest()!.emit(sse("task.status", { ...base, status: "queued", queue_position: 1 }, "t-1")));
    expect(screen.getByText("排隊中（第 1 位）")).toBeInTheDocument();
    act(() => sources.latest()!.emit(sse("task.status", { ...base, status: "running", queue_position: null }, "t-1")));
    expect(screen.queryByTestId("queue-position")).not.toBeInTheDocument();
    expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "running");
  });
});
