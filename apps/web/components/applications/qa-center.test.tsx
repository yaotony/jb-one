import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import QaPage from "@/app/qa/page";
import { fail, mockApi, ok } from "@/test/admin-helpers";
import { QA_APP, makePassRate, makeQaRun } from "@/test/qa-fixtures";

import { QaCenter } from "./qa-center";

const APP_B = { id: "a-2", code: "leave", name: "請假系統", project_id: "p-2" };

const rates = [
  makePassRate(),
  makePassRate({ application: APP_B, total: 0, passed: 0, rate: null }),
];

const runs = [
  makeQaRun({ id: "qa-1", version: 2, status: "failed" }),
  makeQaRun({ id: "qa-2", version: 1, status: "passed", application: APP_B, triggered_by: "user" }),
];

function route(handler?: (url: URL) => Response) {
  return {
    "GET /api/v1/qa/runs": ({ url }: { url: URL }) =>
      handler?.(url) ?? ok(runs, { page: 1, page_size: 20, total: runs.length, pass_rates: rates }),
  };
}

describe("QA 中心", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("列出最近的執行：應用、版本、狀態、各類型摘要、觸發方式，連到該應用測試分頁的明細", async () => {
    mockApi(route());
    render(<QaCenter />);
    const table = await screen.findByRole("table", { name: "QA 執行列表" });
    const failedRow = within(table).getByText("IT 需求單").closest("tr")!;
    expect(failedRow).toHaveTextContent("v2");
    expect(failedRow).toHaveTextContent("未通過");
    expect(failedRow).toHaveTextContent("API 4/5");
    expect(failedRow).toHaveTextContent("AI 生成流程");
    expect(within(failedRow).getByRole("link", { name: "IT 需求單" })).toHaveAttribute(
      "href",
      "/applications/a-1?tab=tests&run=qa-1",
    );
    const passedRow = within(table).getByText("請假系統").closest("tr")!;
    expect(within(passedRow).getByRole("link", { name: "請假系統" })).toHaveAttribute(
      "href",
      "/applications/a-2?tab=tests&run=qa-2",
    );
    expect(passedRow).toHaveTextContent("手動");
  });

  it("每個應用最近 30 天的通過率；rate 為 null 顯示「—」", async () => {
    mockApi(route());
    render(<QaCenter />);
    const table = await screen.findByRole("table", { name: "各應用通過率" });
    const rowA = within(table).getByText("IT 需求單").closest("tr")!;
    expect(rowA).toHaveTextContent("3／4");
    expect(rowA).toHaveTextContent("75%");
    const rowB = within(table).getByText("請假系統").closest("tr")!;
    expect(rowB).toHaveTextContent("0／0");
    expect(rowB).toHaveTextContent("—");
    expect(rowB).not.toHaveTextContent("%");
  });

  it("依應用篩選：下拉選項取自 meta.pass_rates，篩選後帶 application_id 並回到第 1 頁", async () => {
    const api = mockApi(route());
    render(<QaCenter />);
    await screen.findByRole("table", { name: "QA 執行列表" });
    const select = screen.getByLabelText("應用");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["全部應用", "IT 需求單", "請假系統"]);

    await userEvent.selectOptions(select, "a-2");
    await waitFor(() => expect(api.calls.at(-1)?.url.searchParams.get("application_id")).toBe("a-2"));
    expect(api.calls.at(-1)?.url.searchParams.get("page")).toBe("1");
  });

  it("篩選後後端只回一個應用的通過率，下拉選項與通過率表不會縮水", async () => {
    const api = mockApi(
      route((url) =>
        url.searchParams.get("application_id")
          ? ok([runs[1]], { page: 1, page_size: 20, total: 1, pass_rates: [rates[1]] })
          : ok(runs, { page: 1, page_size: 20, total: 2, pass_rates: rates }),
      ),
    );
    render(<QaCenter />);
    await screen.findByRole("table", { name: "各應用通過率" });
    await userEvent.selectOptions(screen.getByLabelText("應用"), "a-2");
    await waitFor(() => expect(api.calls.at(-1)?.url.searchParams.get("application_id")).toBe("a-2"));
    await waitFor(() => expect(within(screen.getByRole("table", { name: "QA 執行列表" })).queryByText("IT 需求單")).not.toBeInTheDocument());
    expect(within(screen.getByLabelText("應用")).getAllByRole("option")).toHaveLength(3);
    expect(within(screen.getByRole("table", { name: "各應用通過率" })).getByText("IT 需求單")).toBeInTheDocument();
  });

  it("依狀態篩選：帶 status 參數；沒有符合的顯示空狀態", async () => {
    const api = mockApi(
      route((url) =>
        url.searchParams.get("status") === "error"
          ? ok([], { page: 1, page_size: 20, total: 0, pass_rates: rates })
          : ok(runs, { page: 1, page_size: 20, total: 2, pass_rates: rates }),
      ),
    );
    render(<QaCenter />);
    await screen.findByRole("table", { name: "QA 執行列表" });
    const select = screen.getByLabelText("狀態");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "全部狀態",
      "排隊中",
      "執行中",
      "通過",
      "未通過",
      "已取消",
      "環境異常",
    ]);
    await userEvent.selectOptions(select, "error");
    await waitFor(() => expect(api.calls.at(-1)?.url.searchParams.get("status")).toBe("error"));
    expect(await screen.findByText("沒有符合條件的 QA 執行")).toBeInTheDocument();
  });

  it("沒有任何執行與通過率：空狀態", async () => {
    mockApi(route(() => ok([], { page: 1, page_size: 20, total: 0, pass_rates: [] })));
    render(<QaCenter />);
    expect(await screen.findByText("還沒有 QA 執行")).toBeInTheDocument();
    expect(screen.getByText("最近 30 天還沒有已完成的 QA 執行。")).toBeInTheDocument();
  });

  it("載入失敗顯示錯誤", async () => {
    mockApi(route(() => fail(500, "INTERNAL_ERROR", "壞掉了")));
    render(<QaCenter />);
    expect(await screen.findByRole("alert")).toHaveTextContent("壞掉了");
  });
});

describe("/qa 頁面", () => {
  it("標題與內容", async () => {
    mockApi(route());
    render(<QaPage />);
    expect(screen.getByRole("heading", { level: 1, name: "QA 自動測試" })).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: "QA 執行列表" })).toBeInTheDocument();
    expect(QA_APP.name).toBe("IT 需求單");
  });
});
