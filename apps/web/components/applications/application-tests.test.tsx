import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeApplication } from "@/test/application-fixtures";
import { EMPTY_QA_SUMMARY, makeQaDetail, makeQaRun, makeQaSummary } from "@/test/qa-fixtures";

import { ApplicationTests } from "./application-tests";

const page = (total: number) => ({ page: 1, page_size: 20, total });

const runs = [
  makeQaRun({ id: "qa-2", version: 3, status: "passed", triggered_by: "user", requested_by: { id: "u-1", username: "alice" }, summary: makeQaSummary({ failed: 0, passed: 7, failed_cases: [], by_type: { api: { total: 5, passed: 5, failed: 0, error: 0, skipped: 0 }, workflow: { total: 2, passed: 2, failed: 0, error: 0, skipped: 0 } } }) }),
  makeQaRun({ id: "qa-1", version: 2, status: "failed" }),
];

function listRoute(items = runs, canRun: boolean | undefined = true) {
  const meta = canRun === undefined ? page(items.length) : { ...page(items.length), can_run: canRun };
  return { "GET /api/v1/applications/a-1/qa/runs": () => ok(items, meta) };
}

function detailRoute(detail = makeQaDetail()) {
  return { [`GET /api/v1/qa/runs/${detail.id}`]: () => ok(detail) };
}

describe("測試分頁：執行列表", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("每筆顯示版本、狀態、各類型通過數、觸發方式、開始與完成時間", async () => {
    mockApi(listRoute());
    render(<ApplicationTests application={makeApplication()} />);
    const table = await screen.findByRole("table", { name: "QA 執行列表" });
    const row = (version: number) =>
      within(table)
        .getAllByRole("row")
        .find((r) => within(r).queryByText(`v${version}`) !== null)!;

    expect(row(3)).toHaveTextContent("通過");
    expect(row(3)).toHaveTextContent("API 5/5");
    expect(row(3)).toHaveTextContent("流程 2/2");
    expect(row(3)).toHaveTextContent("手動");
    expect(row(2)).toHaveTextContent("未通過");
    expect(row(2)).toHaveTextContent("API 4/5");
    expect(row(2)).toHaveTextContent("權限 2/2");
    expect(row(2)).toHaveTextContent("AI 生成流程");
    expect(row(2)).toHaveTextContent("2026-12-26");
  });

  it("沒有執行：顯示空狀態；queued 的執行沒有各類型摘要顯示「—」", async () => {
    mockApi(listRoute([]));
    const { unmount } = render(<ApplicationTests application={makeApplication()} />);
    expect(await screen.findByText("還沒有 QA 執行")).toBeInTheDocument();
    unmount();

    mockApi(listRoute([makeQaRun({ status: "queued", summary: EMPTY_QA_SUMMARY, started_at: null, completed_at: null })]));
    render(<ApplicationTests application={makeApplication()} />);
    const table = await screen.findByRole("table", { name: "QA 執行列表" });
    expect(within(table).getByText("排隊中")).toBeInTheDocument();
    expect(within(table).queryByLabelText("各類型通過數")).not.toBeInTheDocument();
  });

  it("載入失敗顯示錯誤", async () => {
    mockApi({ "GET /api/v1/applications/a-1/qa/runs": () => fail(500, "INTERNAL_ERROR", "資料庫忙碌") });
    render(<ApplicationTests application={makeApplication()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("資料庫忙碌");
  });

  it("有進行中的執行時自動輪詢，結束後停止", async () => {
    let calls = 0;
    mockApi({
      "GET /api/v1/applications/a-1/qa/runs": () => {
        calls += 1;
        return ok([makeQaRun({ status: calls < 3 ? "running" : "passed", summary: makeQaSummary({ failed: 0, passed: 7 }) })], page(1));
      },
    });
    render(<ApplicationTests application={makeApplication()} pollIntervalMs={10} />);
    await screen.findByText("執行中");
    await waitFor(() => expect(screen.getByText("通過")).toBeInTheDocument());
    const settled = calls;
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(calls).toBe(settled);
  });

  it("下一頁帶 page 參數重新載入", async () => {
    const api = mockApi({
      "GET /api/v1/applications/a-1/qa/runs": () => ok(runs, { page: 1, page_size: 20, total: 45 }),
    });
    render(<ApplicationTests application={makeApplication()} />);
    await screen.findByRole("table", { name: "QA 執行列表" });
    await userEvent.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(api.calls.at(-1)?.url.searchParams.get("page")).toBe("2"));
  });
});

describe("測試分頁：執行明細", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("?run= 直接顯示明細：摘要、案例的類型、標題、結果、訊息", async () => {
    mockApi({ ...listRoute(), ...detailRoute() });
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-1" />);
    const table = await screen.findByRole("table", { name: "案例結果" });
    expect(screen.getByRole("region", { name: "QA 執行明細" })).toHaveTextContent("v2 的 QA 執行");
    expect(screen.getByLabelText("執行摘要")).toHaveTextContent("總數7");
    const failedRow = within(table).getByText("建立需求單").closest("tr")!;
    expect(failedRow).toHaveTextContent("API");
    expect(failedRow).toHaveTextContent("失敗");
    expect(failedRow).toHaveTextContent("預期 201，實際 500");
    expect(failedRow).toHaveTextContent("120 ms");
    const passedRow = within(table).getByText("未登入不能讀取").closest("tr")!;
    expect(passedRow).toHaveTextContent("權限");
    expect(passedRow).toHaveTextContent("通過");
    // 沒有日誌摘錄的案例沒有展開按鈕
    expect(within(passedRow).queryByRole("button")).not.toBeInTheDocument();
  });

  it("展開與收合日誌摘錄", async () => {
    mockApi({ ...listRoute(), ...detailRoute() });
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-1" />);
    await screen.findByRole("table", { name: "案例結果" });
    expect(screen.queryByLabelText("日誌摘錄：建立需求單")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "展開日誌：建立需求單" }));
    expect(screen.getByLabelText("日誌摘錄：建立需求單")).toHaveTextContent("POST /it_request/items -> 500");
    await userEvent.click(screen.getByRole("button", { name: "收合日誌：建立需求單" }));
    expect(screen.queryByLabelText("日誌摘錄：建立需求單")).not.toBeInTheDocument();
  });

  it("環境錯誤：顯示 error_code 與 error_message", async () => {
    mockApi({
      ...listRoute(),
      ...detailRoute(
        makeQaDetail({
          status: "error",
          summary: EMPTY_QA_SUMMARY,
          results: [],
          error_code: "QA_ENVIRONMENT_UNAVAILABLE",
          error_message: "測試環境沒有回應",
        }),
      ),
    });
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-1" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("QA 環境無法使用");
    expect(alert).toHaveTextContent("測試環境沒有回應");
    expect(alert).toHaveTextContent("QA_ENVIRONMENT_UNAVAILABLE");
  });

  it("下載完整日誌：呼叫 logs 端點，用 Blob 下載成 qa-run-<id>.log", async () => {
    const api = mockApi({
      ...listRoute(),
      ...detailRoute(),
      "GET /api/v1/qa/runs/qa-1/logs": () =>
        ok({ qa_run_id: "qa-1", available: true, content: "line1\nline2", size: 11, truncated: false }),
    });
    const createObjectURL = vi.fn(() => "blob:qa-log");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("qa-run-qa-1.log");
      expect(this.href).toBe("blob:qa-log");
    });
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-1" />);
    await screen.findByRole("table", { name: "案例結果" });

    await userEvent.click(screen.getByRole("button", { name: "下載完整日誌" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(api.calls.some((c) => c.key === "GET /api/v1/qa/runs/qa-1/logs")).toBe(true);
    const blob = (createObjectURL.mock.calls[0] as unknown as [Blob])[0];
    expect(await blob.text()).toBe("line1\nline2");
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:qa-log");
    expect(await screen.findByText("已下載日誌。")).toBeInTheDocument();
    click.mockRestore();
  });

  it("日誌不存在：不下載，顯示說明；日誌被截斷：提示只有結尾", async () => {
    const logs = { available: false };
    mockApi({
      ...listRoute(),
      ...detailRoute(),
      "GET /api/v1/qa/runs/qa-1/logs": () =>
        ok({ qa_run_id: "qa-1", available: logs.available, content: "tail", size: 99999, truncated: true }),
    });
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => {} }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-1" />);
    await screen.findByRole("table", { name: "案例結果" });

    await userEvent.click(screen.getByRole("button", { name: "下載完整日誌" }));
    expect(await screen.findByText("這次執行沒有可下載的日誌。")).toBeInTheDocument();
    expect(click).not.toHaveBeenCalled();

    logs.available = true;
    await userEvent.click(screen.getByRole("button", { name: "下載完整日誌" }));
    expect(await screen.findByText("日誌太長，下載的檔案只包含結尾部分。")).toBeInTheDocument();
    click.mockRestore();
  });

  it("進行中的執行可取消（can_cancel），取消後重新載入", async () => {
    let status: "running" | "cancelled" = "running";
    const api = mockApi({
      ...listRoute([makeQaRun({ id: "qa-1", status: "running", can_cancel: true })]),
      "GET /api/v1/qa/runs/qa-1": () =>
        ok(makeQaDetail({ status, can_cancel: status === "running", results: [], summary: EMPTY_QA_SUMMARY })),
      "POST /api/v1/qa/runs/qa-1/cancel": () => {
        status = "cancelled";
        return ok(makeQaRun({ status: "cancelled" }));
      },
    });
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-1" pollIntervalMs={5000} />);
    await userEvent.click(await screen.findByRole("button", { name: "取消執行" }));
    await waitFor(() => expect(api.calls.some((c) => c.key === "POST /api/v1/qa/runs/qa-1/cancel")).toBe(true));
    await waitFor(() => expect(screen.queryByRole("button", { name: "取消執行" })).not.toBeInTheDocument());
    expect(within(screen.getByRole("region", { name: "QA 執行明細" })).getByText("已取消")).toBeInTheDocument();
  });

  it("不能取消（can_cancel=false）時沒有取消按鈕", async () => {
    mockApi({ ...listRoute(), ...detailRoute(makeQaDetail({ status: "running", can_cancel: false })) });
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-1" pollIntervalMs={5000} />);
    await screen.findByRole("region", { name: "QA 執行明細" });
    expect(screen.queryByRole("button", { name: "取消執行" })).not.toBeInTheDocument();
  });

  it("找不到明細（404）與「回到執行列表」", async () => {
    mockApi({
      ...listRoute(),
      "GET /api/v1/qa/runs/qa-x": () => fail(404, "NOT_FOUND", "找不到"),
    });
    render(<ApplicationTests application={makeApplication()} initialRunId="qa-x" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這次 QA 執行");
    await userEvent.click(screen.getByRole("button", { name: "← 回到執行列表" }));
    expect(await screen.findByRole("table", { name: "QA 執行列表" })).toBeInTheDocument();
  });

  it("從列表點「查看明細」開啟明細", async () => {
    mockApi({ ...listRoute(), ...detailRoute() });
    render(<ApplicationTests application={makeApplication()} />);
    await userEvent.click(await screen.findByRole("button", { name: "查看 v2 的執行明細" }));
    expect(await screen.findByRole("table", { name: "案例結果" })).toBeInTheDocument();
  });
});

describe("測試分頁：重新執行 QA", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("按「重新執行 QA」：POST 後直接顯示新執行的明細", async () => {
    const api = mockApi({
      ...listRoute(),
      "POST /api/v1/applications/a-1/qa/runs": () =>
        ok(makeQaRun({ id: "qa-9", status: "queued", summary: EMPTY_QA_SUMMARY }), {}, 202),
      "GET /api/v1/qa/runs/qa-9": () =>
        ok(makeQaDetail({ id: "qa-9", status: "queued", summary: EMPTY_QA_SUMMARY, results: [], can_cancel: true })),
    });
    render(<ApplicationTests application={makeApplication()} pollIntervalMs={5000} />);
    await userEvent.click(await screen.findByRole("button", { name: "重新執行 QA" }));
    expect(await screen.findByRole("region", { name: "QA 執行明細" })).toBeInTheDocument();
    const post = api.calls.find((c) => c.method === "POST")!;
    expect(JSON.parse(post.body!)).toEqual({});
  });

  it("409 QA_RUN_IN_PROGRESS：顯示人話訊息", async () => {
    mockApi({
      ...listRoute(),
      "POST /api/v1/applications/a-1/qa/runs": () => fail(409, "QA_RUN_IN_PROGRESS", "conflict"),
    });
    render(<ApplicationTests application={makeApplication()} />);
    await userEvent.click(await screen.findByRole("button", { name: "重新執行 QA" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("已經有進行中的 QA 執行");
    expect(screen.getByRole("table", { name: "QA 執行列表" })).toBeInTheDocument();
  });

  it("409 APP_NOT_DEPLOYED 與 403 的訊息", async () => {
    const code = { current: "APP_NOT_DEPLOYED" };
    mockApi({
      ...listRoute(),
      "POST /api/v1/applications/a-1/qa/runs": () =>
        code.current === "APP_NOT_DEPLOYED" ? fail(409, "APP_NOT_DEPLOYED", "x") : fail(403, "FORBIDDEN", "x"),
    });
    render(<ApplicationTests application={makeApplication()} />);
    await userEvent.click(await screen.findByRole("button", { name: "重新執行 QA" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("還沒有部署到測試環境");
    code.current = "FORBIDDEN";
    await userEvent.click(screen.getByRole("button", { name: "重新執行 QA" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("你沒有權限執行或取消"));
  });

  it("沒有權限（meta.can_run=false）不顯示按鈕，即使應用可以管理", async () => {
    mockApi(listRoute(runs.map((run) => ({ ...run, can_run: false })), false));
    render(<ApplicationTests application={makeApplication({ can_manage: true })} />);
    await screen.findByRole("table", { name: "QA 執行列表" });
    expect(screen.queryByRole("button", { name: "重新執行 QA" })).not.toBeInTheDocument();
  });

  it("列表是空的：Project 成員（meta.can_run=true）不是 owner 也看得到按鈕", async () => {
    mockApi(listRoute([], true));
    const { unmount } = render(<ApplicationTests application={makeApplication({ can_manage: false })} />);
    expect(await screen.findByRole("button", { name: "重新執行 QA" })).toBeEnabled();
    unmount();

    mockApi(listRoute([], false));
    render(<ApplicationTests application={makeApplication({ can_manage: true })} />);
    await screen.findByText("還沒有 QA 執行");
    expect(screen.queryByRole("button", { name: "重新執行 QA" })).not.toBeInTheDocument();
  });

  it("回應沒有 meta.can_run 時退回看應用的 can_manage", async () => {
    mockApi(listRoute([], undefined));
    render(<ApplicationTests application={makeApplication({ can_manage: true })} />);
    expect(await screen.findByRole("button", { name: "重新執行 QA" })).toBeEnabled();
  });

  it("還沒有測試版本：按鈕 disabled 並說明", async () => {
    mockApi(listRoute());
    render(<ApplicationTests application={makeApplication({ test_version_id: null, test_version: null })} />);
    expect(await screen.findByRole("button", { name: "重新執行 QA" })).toBeDisabled();
    expect(screen.getByText("先部署一個版本到測試環境才能執行 QA")).toBeInTheDocument();
  });
});
