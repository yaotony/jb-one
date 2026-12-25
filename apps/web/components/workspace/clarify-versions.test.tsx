import type { ProjectContext } from "@jb-one/shared-types";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions, makeProject } from "@/test/project-fixtures";
import { GENERATE, fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeSpec } from "@/test/workspace-fixtures";
import { Workspace } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

function setup(world: World = newWorld()) {
  const sources = fakeEventSources();
  render(<Workspace projectId="p-1" clientOptions={{ ...clientOptions(fakeBackend(world)), eventSource: sources.factory }} />);
  return { world, sources };
}

async function connected(sources: ReturnType<typeof fakeEventSources>) {
  await waitFor(() => expect(sources.instances).toHaveLength(1));
  return sources.latest()!;
}

const conversationItem = (title: string) =>
  screen.getAllByRole("listitem").find((item) => within(item).queryByText(title)) as HTMLElement;

const QUESTIONS = ["要管理哪些設備類別？", "誰可以核准借用？"];

function makeContext(overrides: Partial<ProjectContext> = {}): ProjectContext {
  return {
    project_id: "p-1",
    summary: "- 系統目的：設備借用\n- 角色：員工、主管",
    token_estimate: 42,
    source_task_id: "t-1",
    updated_at: "2026-12-25T03:10:00Z",
    max_tokens: 60000,
    max_messages: 30,
    summary_max_tokens: 800,
    documents: [],
    ...overrides,
  };
}

describe("釐清問答：等待你的回覆（#28）", () => {
  it("Agent 提問後右欄與左欄顯示等待回覆；在同一段對話回覆會送一般訊息讓任務接續", async () => {
    const { world, sources } = setup();
    const source = await connected(sources);
    await userEvent.type(await screen.findByLabelText("訊息內容"), "幫我建一套設備管理系統{Enter}");
    await waitFor(() => expect(world.calls.some((c) => c.path === GENERATE)).toBe(true));
    const taskId = Object.keys(world.tasks)[0]!;
    const childId = `${taskId}-requirement`;
    await screen.findByTestId("task-progress");

    const base = { conversation_id: "c-1", stage: null, error: null };
    act(() => {
      source.emit(sse("task.status", { ...base, task_id: taskId, parent_task_id: null, status: "running" }, taskId));
      source.emit(
        sse(
          "task.status",
          { ...base, task_id: childId, parent_task_id: taskId, stage: "requirement", status: "waiting_user", questions: QUESTIONS },
          childId,
        ),
      );
      source.emit(sse("task.status", { ...base, task_id: taskId, parent_task_id: null, status: "waiting_user" }, taskId));
    });

    const notice = await screen.findByTestId("waiting-user");
    expect(notice).toHaveTextContent("等待你的回覆");
    expect(within(notice).getAllByRole("listitem").map((li) => li.textContent)).toEqual(QUESTIONS);
    expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "waiting_user");
    expect(screen.getByTestId("waiting-hint")).toBeInTheDocument();
    await waitFor(() =>
      expect(within(conversationItem("請假流程需求")).getByText("等待你的回覆")).toHaveAttribute("data-tone", "warn"),
    );

    // 回覆：任務等待中，送一般訊息（後端視為回覆並接續），不另開任務
    const generateCalls = world.calls.filter((c) => c.path === GENERATE).length;
    await userEvent.type(screen.getByLabelText("訊息內容"), "1. 筆電 2. 部門主管{Enter}");
    await waitFor(() =>
      expect(world.calls.some((c) => c.method === "POST" && c.path === "/api/v1/conversations/c-1/messages")).toBe(true),
    );
    expect(world.calls.filter((c) => c.path === GENERATE)).toHaveLength(generateCalls);

    act(() => {
      source.emit(sse("task.status", { ...base, task_id: taskId, parent_task_id: null, status: "running" }, taskId));
    });
    await waitFor(() => expect(screen.queryByTestId("waiting-user")).not.toBeInTheDocument());
    expect(within(conversationItem("請假流程需求")).getByText("進行中")).toBeInTheDocument();
  });
});

describe("文件版本切換與確認（#28）", () => {
  const specs = () => [
    makeSpec({ id: "s-prd-2", version: 2, supersedes_id: "s-prd-1", created_at: "2026-12-25T04:00:00Z" }),
    makeSpec({ id: "s-prd-1", version: 1, status: "confirmed" }),
  ];
  const contents = () => ({
    "s-prd-2": { ...specs()[0]!, content: "# PRD v2\n\n報名需主管核准", structured: null },
    "s-prd-1": { ...specs()[1]!, content: "# PRD v1\n\n報名免核准", structured: null },
  });

  it("Owner 可以切換舊版並確認新版；確認後舊的已確認版改為已被取代", async () => {
    const world = newWorld({ specs: specs(), specContents: contents() });
    setup(world);
    const outputs = await screen.findByRole("list", { name: "產出文件清單" });
    await userEvent.click(within(outputs).getByRole("button", { name: /PRD\.md/ }));

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("報名需主管核准")).toBeInTheDocument();
    const select = await within(dialog).findByRole("combobox", { name: "切換版本" });
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["v2", "v1（已確認）"]);
    expect(within(dialog).getByTestId("doc-status")).toHaveTextContent("草稿");

    // 切到 v1 看舊內容，再切回 v2 確認
    await userEvent.selectOptions(select, "s-prd-1");
    expect(await within(dialog).findByText("報名免核准")).toBeInTheDocument();
    expect(within(dialog).getByTestId("doc-status")).toHaveTextContent("已確認");
    expect(within(dialog).queryByRole("button", { name: "確認此版" })).not.toBeInTheDocument();
    await userEvent.selectOptions(select, "s-prd-2");
    await within(dialog).findByText("報名需主管核准");

    await userEvent.click(within(dialog).getByRole("button", { name: "確認此版" }));
    await waitFor(() => expect(within(dialog).getByTestId("doc-status")).toHaveTextContent("已確認"));
    expect(world.calls.some((c) => c.method === "POST" && c.path === "/api/v1/specifications/s-prd-2/confirm")).toBe(true);
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["v2（已確認）", "v1"]);
    await userEvent.selectOptions(select, "s-prd-1");
    await waitFor(() => expect(within(dialog).getByTestId("doc-status")).toHaveTextContent("已被取代"));

    await userEvent.click(within(dialog).getByRole("button", { name: "關閉預覽" }));
    expect(within(screen.getByRole("list", { name: "產出文件清單" })).getByText("已確認")).toBeInTheDocument();
  });

  it("一般成員看得到版本與狀態，但沒有確認按鈕", async () => {
    const world = newWorld({
      project: makeProject({ my_role: "member", can_write: false }),
      specs: specs(),
      specContents: contents(),
    });
    setup(world);
    const outputs = await screen.findByRole("list", { name: "產出文件清單" });
    await userEvent.click(within(outputs).getByRole("button", { name: /PRD\.md/ }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("報名需主管核准");
    await within(dialog).findByRole("combobox", { name: "切換版本" });
    expect(within(dialog).queryByRole("button", { name: "確認此版" })).not.toBeInTheDocument();
  });
});

describe("AI 記得的專案摘要（#28）", () => {
  it("可以展開看摘要並重新整理", async () => {
    const world = newWorld({ context: makeContext(), refreshedSummary: "- 重新整理後：設備借用與盤點" });
    setup(world);
    const section = await screen.findByTestId("project-summary");
    await userEvent.click(within(section).getByText("AI 記得的專案摘要"));
    expect(await within(section).findByText("系統目的：設備借用")).toBeInTheDocument();
    expect(within(section).getByText(/約 42 tokens/)).toBeInTheDocument();

    await userEvent.click(within(section).getByRole("button", { name: "重新整理摘要" }));
    expect(await within(section).findByText("重新整理後：設備借用與盤點")).toBeInTheDocument();
    expect(world.calls.some((c) => c.method === "POST" && c.path === "/api/v1/projects/p-1/context/refresh")).toBe(true);
  });

  it("還沒有摘要時顯示說明；唯讀身分沒有重新整理按鈕", async () => {
    const world = newWorld({
      project: makeProject({ my_role: null, can_write: false }),
      context: makeContext({ summary: "", token_estimate: 0, updated_at: null }),
    });
    setup(world);
    const section = await screen.findByTestId("project-summary");
    await userEvent.click(within(section).getByText("AI 記得的專案摘要"));
    expect(await within(section).findByText(/還沒有摘要/)).toBeInTheDocument();
    expect(within(section).queryByRole("button", { name: "重新整理摘要" })).not.toBeInTheDocument();
  });
});
