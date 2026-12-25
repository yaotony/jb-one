import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, errorBody, ok, summaryAdmin, summaryUser } from "@/test/project-fixtures";
import { DashboardFigures } from "./dashboard-figures";

const asFetch = (fn: unknown) => fn as typeof fetch & ReturnType<typeof vi.fn>;

describe("DashboardFigures", () => {
  it("一般使用者：只有「我的專案」，沒有使用者數", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok(summaryUser))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);

    const projects = await screen.findByTestId("figure-projects");
    expect(projects).toHaveTextContent("我的專案");
    expect(projects).toHaveTextContent("3");
    expect(screen.queryByTestId("figure-users")).not.toBeInTheDocument();
    expect(screen.queryByText("使用者數")).not.toBeInTheDocument();
    expect(fetchImpl.mock.calls[0]?.[0]).toBe("http://api.test/api/v1/dashboard/summary");
  });

  it("管理者：多一格「使用者數」", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok(summaryAdmin))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByTestId("figure-users")).toHaveTextContent("48");
    expect(screen.getByTestId("figure-projects")).toHaveTextContent("12");
  });

  it("數字是 0 也要顯示（有資料）；缺欄位才不顯示", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok({ projects_count: 0, users_count: 0 }))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByTestId("figure-users")).toHaveTextContent("0");
  });

  it("載入中顯示 loading", () => {
    const pending = asFetch(vi.fn(() => new Promise<Response>(() => {})));
    render(<DashboardFigures clientOptions={clientOptions(pending)} />);
    expect(screen.getByRole("status")).toHaveTextContent("正在載入數字");
  });

  it("未登入：顯示錯誤而不是 0", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(errorBody("UNAUTHORIZED", "請先登入"), 401)));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("重新登入");
    expect(screen.queryByTestId("figure-projects")).not.toBeInTheDocument();
  });

  it("回應格式不對：顯示錯誤", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok({ foo: 1 }))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("格式不正確");
  });

  it("成員：進行中 AI 任務與等待我回覆的對話（0 也顯示）；沒有管理者數字", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () => jsonResponse(ok({ projects_count: 3, ai_tasks_running: 2, conversations_waiting_me: 0 }))),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByTestId("figure-ai-running")).toHaveTextContent("進行中 AI 任務");
    expect(screen.getByTestId("figure-ai-running")).toHaveTextContent("2");
    expect(screen.getByTestId("figure-waiting-me")).toHaveTextContent("等待我回覆的對話");
    expect(screen.getByTestId("figure-waiting-me")).toHaveTextContent("0");
    expect(screen.queryByTestId("figure-ai-cost")).not.toBeInTheDocument();
    expect(screen.queryByTestId("figure-ai-7d")).not.toBeInTheDocument();
    expect(screen.queryByText("本月模型成本")).not.toBeInTheDocument();
  });

  it("管理者：本月模型成本與上限百分比、成功／失敗任務（7 日）", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(
          ok({
            ...summaryAdmin,
            ai_tasks_running: 1,
            conversations_waiting_me: 4,
            ai_cost_month_twd: 1234.56,
            ai_budget_pct: 61.7,
            ai_tasks_7d: { succeeded: 18, failed: 3 },
          }),
        ),
      ),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    const cost = await screen.findByTestId("figure-ai-cost");
    expect(cost).toHaveTextContent("本月模型成本");
    expect(cost).toHaveTextContent("NT$1,235");
    expect(cost).toHaveTextContent("佔每月上限 61.7%");
    const week = screen.getByTestId("figure-ai-7d");
    expect(week).toHaveTextContent("AI 任務（7 日）");
    expect(screen.getByTestId("ai-7d-succeeded")).toHaveTextContent("18");
    expect(screen.getByTestId("ai-7d-failed")).toHaveTextContent("3");
    expect(screen.getByTestId("figure-users")).toHaveTextContent("48");
    expect(screen.getByTestId("figure-waiting-me")).toHaveTextContent("4");
  });

  it("後端沒回的欄位不顯示（沒有資料的指標不補 0）", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok({ projects_count: 1 }))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByTestId("figure-projects");
    for (const id of ["figure-ai-running", "figure-waiting-me", "figure-ai-cost", "figure-ai-7d", "figure-users"]) {
      expect(screen.queryByTestId(id)).not.toBeInTheDocument();
    }
  });
});
