import { render, screen, within } from "@testing-library/react";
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

  it("等我簽核、我的應用（#84）：有欄位才顯示，0 也顯示，連到待簽頁與應用程式中心", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () => jsonResponse(ok({ projects_count: 3, approvals_waiting_me: 0, my_apps_count: 2 }))),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    const waiting = await screen.findByTestId("figure-approvals-waiting");
    expect(waiting).toHaveTextContent("等我簽核");
    expect(waiting).toHaveTextContent("0");
    expect(within(waiting).getByRole("link")).toHaveAttribute("href", "/applications/inbox");
    const apps = screen.getByTestId("figure-my-apps");
    expect(apps).toHaveTextContent("我的應用");
    expect(apps).toHaveTextContent("2");
    expect(within(apps).getByRole("link")).toHaveAttribute("href", "/applications/mine");
  });

  it("後端沒回這兩個欄位（runtime 取不到）：整格不顯示，不補 0", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok(summaryUser))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByTestId("figure-projects");
    expect(screen.queryByTestId("figure-approvals-waiting")).not.toBeInTheDocument();
    expect(screen.queryByTestId("figure-my-apps")).not.toBeInTheDocument();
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

  it("有備份紀錄：「最近一次備份」顯示狀態、時間與大小", async () => {
    const finished = "2026-12-25T02:33:00+08:00";
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(
          ok({
            ...summaryAdmin,
            last_backup: {
              id: "b1",
              kind: "postgres",
              status: "succeeded",
              started_at: "2026-12-25T02:30:00+08:00",
              finished_at: finished,
              size_bytes: 5 * 1024 * 1024,
            },
          }),
        ),
      ),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    const card = await screen.findByTestId("figure-last-backup");
    expect(card).toHaveTextContent("最近一次備份");
    expect(screen.getByTestId("last-backup-status")).toHaveTextContent("成功");
    expect(screen.getByTestId("last-backup-status")).not.toHaveClass("text-bad");
    expect(card).toHaveTextContent("5.0 MB");
    const time = card.querySelector("time");
    expect(time).toHaveAttribute("dateTime", finished);
    const local = new Date(finished);
    expect(time).toHaveTextContent(`${String(local.getHours()).padStart(2, "0")}:${String(local.getMinutes()).padStart(2, "0")}`);
  });

  it("最近一次備份失敗：狀態標紅、沒有大小", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(
          ok({
            projects_count: 1,
            last_backup: {
              id: "b2",
              kind: "postgres",
              status: "failed",
              started_at: null,
              finished_at: "2026-12-25T02:31:00Z",
              size_bytes: null,
            },
          }),
        ),
      ),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    const status = await screen.findByTestId("last-backup-status");
    expect(status).toHaveTextContent("失敗");
    expect(status).toHaveClass("text-bad");
    expect(screen.getByTestId("figure-last-backup")).not.toHaveTextContent("MB");
  });

  it("沒有備份紀錄（後端沒回 last_backup）：不顯示備份卡片", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok(summaryAdmin))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByTestId("figure-users");
    expect(screen.queryByTestId("figure-last-backup")).not.toBeInTheDocument();
    expect(screen.queryByText("最近一次備份")).not.toBeInTheDocument();
  });

  it("未關閉異常：依嚴重度顯示筆數並連到異常紀錄", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(
          ok({
            projects_count: 3,
            open_incidents: { open_total: 3, by_severity: { critical: 1, high: 0, medium: 2, low: 0 } },
          }),
        ),
      ),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    const figure = await screen.findByTestId("figure-open-incidents");
    expect(figure).toHaveTextContent("未關閉異常");
    expect(screen.getByTestId("open-incidents-total")).toHaveTextContent("3");
    expect(screen.getByTestId("open-incidents-total")).toHaveAttribute("href", "/ops/incidents");
    expect(figure).toHaveTextContent("嚴重 1、中 2");
    expect(screen.queryByTestId("open-incidents-none")).not.toBeInTheDocument();
  });

  it("未關閉異常 0 筆：顯示「無異常」（有資料的狀態），不是隱藏", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(
          ok({
            projects_count: 3,
            open_incidents: { open_total: 0, by_severity: { critical: 0, high: 0, medium: 0, low: 0 } },
          }),
        ),
      ),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByTestId("open-incidents-none")).toHaveTextContent("無異常");
    expect(screen.getByTestId("figure-open-incidents")).toHaveTextContent("未關閉異常");
  });

  it("後端沒回 open_incidents（沒有 ops.incidents.read）：整格不顯示", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok({ projects_count: 3 }))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByTestId("figure-projects");
    expect(screen.queryByTestId("figure-open-incidents")).not.toBeInTheDocument();
    expect(screen.queryByText("無異常")).not.toBeInTheDocument();
  });

  it("本月 QA 通過率、部署、回復（P5-f #78）：有欄位才顯示，0 也顯示", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(
          ok({
            projects_count: 3,
            qa_pass_rate_month: 83.3,
            deployments_month: { test: 7, production: 2 },
            rollbacks_month: { auto: 0, manual: 1 },
          }),
        ),
      ),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByTestId("figure-qa-pass-rate")).toHaveTextContent("83.3%");
    const deployments = screen.getByTestId("figure-deployments-month");
    expect(deployments).toHaveTextContent("本月部署");
    expect(screen.getByTestId("deployments-month-test")).toHaveTextContent("7");
    expect(screen.getByTestId("deployments-month-production")).toHaveTextContent("2");
    expect(within(deployments).getByRole("link")).toHaveAttribute("href", "/applications/deployments");
    const rollbacks = screen.getByTestId("figure-rollbacks-month");
    expect(rollbacks).toHaveTextContent("本月回復");
    expect(screen.getByTestId("rollbacks-month-auto")).toHaveTextContent("0");
    expect(screen.getByTestId("rollbacks-month-manual")).toHaveTextContent("1");
  });

  it("本月沒有計入的 QA 執行（null）：通過率顯示「—」並說明", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () => jsonResponse(ok({ projects_count: 1, qa_pass_rate_month: null }))),
    );
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    const figure = await screen.findByTestId("figure-qa-pass-rate");
    expect(figure).toHaveTextContent("—");
    expect(figure).toHaveTextContent("本月沒有結束的 QA 執行");
  });

  it("看不到任何應用（後端沒回三個欄位）：整格不顯示", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok(summaryUser))));
    render(<DashboardFigures clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByTestId("figure-projects");
    expect(screen.queryByTestId("figure-qa-pass-rate")).not.toBeInTheDocument();
    expect(screen.queryByTestId("figure-deployments-month")).not.toBeInTheDocument();
    expect(screen.queryByTestId("figure-rollbacks-month")).not.toBeInTheDocument();
  });
});
