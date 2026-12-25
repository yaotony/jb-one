import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions } from "@/test/project-fixtures";
import { GENERATE, fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeMessage, makeSpec, makeTask } from "@/test/workspace-fixtures";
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

const cells = () => within(screen.getByRole("list", { name: "任務階段" })).getAllByRole("listitem");

function stepState(label: string) {
  const list = screen.getByRole("list", { name: "目前階段細項" });
  return within(list).getByText(label).closest("li")?.getAttribute("data-state");
}

describe("右欄任務進度（SSE）", () => {
  it("送出需求後出現工單；事件依序讓需求分析變色、Token 更新、文件出現並可預覽", async () => {
    const { world, sources } = setup();
    const source = await connected(sources);
    expect(source.url).toMatch(/\/api\/v1\/projects\/p-1\/events\?ticket=tk-\d+$/);
    expect(world.calls.some((c) => c.method === "POST" && c.path === "/api/v1/ai/events/ticket")).toBe(true);

    await userEvent.type(await screen.findByLabelText("訊息內容"), "幫我建一套設備管理系統{Enter}");
    await waitFor(() => expect(world.calls.some((c) => c.path === GENERATE)).toBe(true));
    const taskId = Object.keys(world.tasks)[0]!;
    const requirementId = `${taskId}-requirement`;

    // 工單列出全部 10 個階段：需求分析等待中，其餘灰字「Phase 3 起提供」
    await waitFor(() => expect(cells()).toHaveLength(10));
    expect(cells()[0]).toHaveAttribute("data-stage", "pending");
    expect(cells()[0]).toHaveTextContent("A02需求分析");
    for (const cell of cells().slice(1)) {
      expect(cell).toHaveAttribute("data-stage", "skipped");
      expect(cell).toHaveTextContent("Phase 3 起提供");
    }
    expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "queued");

    const base = { parent_task_id: null, conversation_id: "c-1", stage: null, error: null };
    const stage = {
      task_id: requirementId,
      parent_task_id: taskId,
      conversation_id: "c-1",
      stage: "requirement",
      agent_code: "A02",
      name: "需求分析",
      order_index: 0,
      error: null,
    };
    act(() => {
      source.emit(sse("task.status", { ...base, task_id: taskId, status: "running" }, taskId));
      source.emit(
        sse(
          "stage.started",
          {
            ...stage,
            status: "running",
            steps: [
              { key: "context", label: "讀取對話與附件" },
              { key: "vision", label: "辨識圖片附件" },
              { key: "generate", label: "產生需求文件" },
              { key: "documents", label: "儲存文件與回覆摘要" },
            ],
          },
          requirementId,
        ),
      );
    });
    expect(cells()[0]).toHaveAttribute("data-stage", "doing");
    expect(stepState("讀取對話與附件")).toBe("done");
    expect(stepState("產生需求文件")).toBe("doing");
    expect(stepState("儲存文件與回覆摘要")).toBe("pending");

    act(() =>
      source.emit(
        sse(
          "usage.updated",
          {
            task_id: requirementId,
            parent_task_id: taskId,
            stage: "requirement",
            step: "generate",
            model: "claude-sonnet-5-5",
            input_tokens: 1200,
            output_tokens: 3400,
            cost_twd: 1.1648,
            total_input_tokens: 1200,
            total_output_tokens: 3400,
            total_cost_twd: 1.1648,
            budget_tokens: 300000,
            used_tokens: 4600,
          },
          requirementId,
        ),
      ),
    );
    const usage = screen.getByTestId("task-usage");
    expect(usage).toHaveTextContent("輸入1,200");
    expect(usage).toHaveTextContent("輸出3,400");
    expect(usage).toHaveTextContent("NT$1.16");
    expect(stepState("儲存文件與回覆摘要")).toBe("doing");

    const prd = makeSpec({ id: "s-prd" });
    world.specContents["s-prd"] = { ...prd, content: "# 設備管理系統 PRD\n\n| 模組 | 說明 |\n|---|---|\n| 借用 | 申請與核准 |", structured: null };
    act(() => {
      source.emit(sse("document.created", { task_id: requirementId, parent_task_id: taskId, specification: prd }, requirementId));
      source.emit(
        sse(
          "message.created",
          {
            message: makeMessage({
              id: "m-agent",
              role: "agent",
              agent_code: "A02",
              author: null,
              is_mine: false,
              content: "需求分析完成，已產出 5 份文件（v1）",
              task_id: taskId,
              created_at: "2026-12-25T03:05:00Z",
            }),
          },
          requirementId,
        ),
      );
      source.emit(sse("stage.completed", { ...stage, status: "succeeded" }, requirementId));
      source.emit(sse("task.status", { ...base, task_id: taskId, status: "succeeded" }, taskId));
    });

    expect(screen.getByRole("button", { name: /PRD\.md/ })).toBeInTheDocument();
    expect(screen.getByText("需求分析完成，已產出 5 份文件（v1）").closest("article")).toHaveAttribute("data-from", "agent");
    expect(cells()[0]).toHaveAttribute("data-stage", "done");
    expect(within(cells()[0]!).getByText("完成")).toHaveClass("stamp");
    expect(screen.getByTestId("task-progress")).toHaveAttribute("data-status", "succeeded");
    expect(within(screen.getByTestId("task-progress")).getByText("已完成")).toBeInTheDocument();
    // 左欄對話狀態也改成已完成
    expect(within(screen.getByRole("button", { name: /請假流程需求/ })).getByText("已完成")).toBeInTheDocument();

    // 點開 Markdown 預覽（GFM 表格）
    await userEvent.click(screen.getByRole("button", { name: /PRD\.md/ }));
    const dialog = await screen.findByRole("dialog", { name: "PRD.md" });
    expect(await within(dialog).findByRole("heading", { name: "設備管理系統 PRD" })).toBeInTheDocument();
    expect(within(dialog).getByRole("table")).toHaveTextContent("申請與核准");
    await userEvent.click(within(dialog).getByRole("button", { name: "關閉預覽" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("階段失敗：格子蓋失敗章、顯示人話原因", async () => {
    const world = newWorld();
    world.tasks.next = makeTask({ id: "t-9", status: "running" }, { status: "running" });
    const { sources } = setup(world);
    const source = await connected(sources);
    await userEvent.type(await screen.findByLabelText("訊息內容"), "設備管理{Enter}");
    await waitFor(() => expect(cells()[0]).toHaveAttribute("data-stage", "doing"));

    const error = { code: "AI_PROVIDER_UNAVAILABLE", message: "需求分析失敗：模型供應商暫時無法使用（已嘗試 4 次）", stage: "requirement" };
    act(() => {
      source.emit(
        sse(
          "stage.failed",
          {
            task_id: "t-9-requirement",
            parent_task_id: "t-9",
            conversation_id: "c-1",
            stage: "requirement",
            agent_code: "A02",
            name: "需求分析",
            order_index: 0,
            status: "failed",
            error,
          },
          "t-9-requirement",
        ),
      );
      source.emit(
        sse("task.status", { task_id: "t-9", parent_task_id: null, conversation_id: "c-1", stage: null, status: "failed", error }, "t-9"),
      );
    });
    expect(cells()[0]).toHaveAttribute("data-stage", "failed");
    expect(screen.getByRole("alert")).toHaveTextContent("模型供應商暫時無法使用");
    expect(stepState("產生需求文件")).toBe("failed");
  });

  it("重新整理後從 API 還原：最後一則有 task_id 的訊息 → 任務樹與文件列表", async () => {
    const world = newWorld();
    world.messages["c-1"] = [
      makeMessage({ id: "m-1", task_id: "t-old" }),
      makeMessage({ id: "m-2", role: "agent", agent_code: "A02", author: null, is_mine: false, content: "完成", task_id: "t-old" }),
    ];
    world.tasks["t-old"] = makeTask(
      { id: "t-old", status: "succeeded", usage: { input_tokens: 5000, output_tokens: 9000, cost_twd: 3.2 } },
      { status: "succeeded" },
    );
    world.specs = [
      makeSpec({ id: "s-srs", document_type: "srs", filename: "SRS.md" }),
      makeSpec({ id: "s-prd" }),
      makeSpec({ id: "s-json", document_type: "structured", filename: "REQUIREMENTS.json" }),
    ];
    setup(world);
    await waitFor(() => expect(cells()[0]).toHaveAttribute("data-stage", "done"));
    expect(screen.getByTestId("task-usage")).toHaveTextContent("5,000");
    const outputs = within(screen.getByRole("list", { name: "產出文件清單" }));
    expect(outputs.getAllByRole("button").map((b) => b.textContent)).toEqual(["PRD.mdv1", "SRS.mdv1", "REQUIREMENTS.jsonv1"]);
  });

  it("對話已有進行中的任務時，送出改成一般訊息（補充）", async () => {
    const world = newWorld();
    world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: "t-run" })];
    world.tasks["t-run"] = makeTask({ id: "t-run", status: "running" }, { status: "running" });
    setup(world);
    await waitFor(() => expect(cells()[0]).toHaveAttribute("data-stage", "doing"));
    await userEvent.type(screen.getByLabelText("訊息內容"), "還要能盤點{Enter}");
    await waitFor(() =>
      expect(world.calls.find((c) => c.method === "POST" && c.path === "/api/v1/conversations/c-1/messages")?.body).toEqual({
        content: "還要能盤點",
        attachment_ids: [],
      }),
    );
    expect(world.calls.some((c) => c.path === GENERATE)).toBe(false);
  });
});

