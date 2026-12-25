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
});
