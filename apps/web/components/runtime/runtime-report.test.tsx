import type { Dsl, RuntimeManifest, RuntimeReportCell, RuntimeReportData, RuntimeReportMeta } from "@jb-one/shared-types";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import { manifest as baseManifest, requestsTo, routedFetch, RT } from "@/test/runtime-fixtures";

import { RuntimeDashboardPage } from "./runtime-dashboard";
import { ReportChart, ReportWidget, RuntimeReportPage } from "./runtime-report";

const REPORT = `GET ${RT}/reports/by_category`;
const EXPORT = `GET ${RT}/reports/by_category/export`;
const DEPARTMENTS = `GET ${RT}/directory/departments`;

const cell = (value: RuntimeReportCell["value"], label: string | null = null): RuntimeReportCell => ({ value, label });

const columns: RuntimeReportData["columns"] = [
  { key: "category", label: "需求分類", kind: "group", type: "enum" },
  { key: "total", label: "件數", kind: "measure", type: "integer", aggregate: "count" },
  { key: "hours", label: "工時合計", kind: "measure", type: "decimal", aggregate: "sum", field: "estimated_hours", scale: 1 },
];

const rows: RuntimeReportCell[][] = [
  [cell("system_dev", "新系統開發"), cell(12), cell("1234.5")],
  [cell("report", "報表需求"), cell(4), cell("80.0")],
  [cell(null), cell(1), cell(null)],
];

function reportData(overrides: Partial<RuntimeReportData> = {}): RuntimeReportData {
  return {
    code: "by_category",
    name: "各分類需求",
    description: "依分類統計需求單",
    entity: { code: "work_request", name: "需求單" },
    kind: "aggregate",
    chart: { type: "table", measure: "total", category: "category", series: null },
    parameters: {
      date_field: "created_at",
      department_field: "requester_dept",
      default_range: "this_month",
      from: "2026-12-01",
      to: "2026-12-31",
      range: "this_month",
      department: null,
    },
    columns,
    rows,
    generated_at: "2026-12-28T03:00:00+00:00",
    ...overrides,
  };
}

const metaOf = (extra: Partial<RuntimeReportMeta> = {}): RuntimeReportMeta => ({
  total: 3,
  truncated: false,
  max_rows: 5000,
  page: 1,
  page_size: 50,
  ...extra,
});

function respond(data: RuntimeReportData, meta: RuntimeReportMeta = metaOf()) {
  return jsonResponse({ success: true, data, meta });
}

const reportPage: Dsl.ReportPage = { code: "category_report", type: "report", title: "分類報表", report: "by_category" };
const manifest: RuntimeManifest = {
  ...baseManifest,
  pages: [...baseManifest.pages, reportPage],
  reports: [
    {
      code: "by_category",
      name: "各分類需求",
      entity: "work_request",
      parameters: { date_field: "created_at", default_range: "this_month", department_field: "requester_dept" },
      chart: { type: "table" },
    },
  ],
};

const departments = {
  success: true,
  data: [
    { id: "d-1", name: "資訊部", parent_id: null, depth: 0 },
    { id: "d-2", name: "財務部", parent_id: null, depth: 0 },
  ],
  meta: {},
};

function renderPage(routes: Record<string, () => Response>, m: RuntimeManifest = manifest) {
  const fetchImpl = routedFetch({ [DEPARTMENTS]: () => jsonResponse(departments), ...routes });
  render(
    <RuntimeReportPage code="it_request" manifest={m} page={reportPage} title="分類報表" clientOptions={clientOptions(fetchImpl)} />,
  );
  return fetchImpl;
}

function lastParams(fetchImpl: ReturnType<typeof vi.fn>, suffix = "/reports/by_category") {
  const calls = requestsTo(fetchImpl, "GET", suffix);
  return calls[calls.length - 1]!.url.searchParams;
}

const createObjectURL = vi.fn(() => "blob:report");
const revokeObjectURL = vi.fn();
let clickSpy: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  URL.createObjectURL = createObjectURL;
  URL.revokeObjectURL = revokeObjectURL;
  clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  createObjectURL.mockClear();
});
afterEach(() => clickSpy.mockRestore());

describe("RuntimeReportPage", () => {
  it("首次載入不帶日期參數，表格依欄位型別格式化，控制項以回應的 parameters 回填", async () => {
    const fetchImpl = renderPage({ [REPORT]: () => respond(reportData()) });
    expect(await screen.findByText("新系統開發")).toBeInTheDocument();

    const first = requestsTo(fetchImpl, "GET", "/reports/by_category")[0]!.url.searchParams;
    expect(first.has("range")).toBe(false);
    expect(first.has("from")).toBe(false);
    expect(first.get("page_size")).toBe("50");

    expect(screen.getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["需求分類", "件數", "工時合計"]);
    const row = screen.getByText("新系統開發").closest("tr")!;
    expect(within(row).getByText("1,234.5")).toBeInTheDocument();
    expect(within(screen.getAllByRole("row")[3]!).getAllByText("—")).toHaveLength(2);
    expect(screen.getByLabelText("日期區間")).toHaveValue("this_month");
    expect(screen.getByLabelText("起日")).toHaveValue("2026-12-01");
    expect(screen.getByLabelText("迄日")).toHaveValue("2026-12-31");
    expect(screen.getByText(/共/)).toHaveTextContent("共 3 列");
  });

  it("切換快速選項帶 range 重新查詢；選部門帶 department_id；選自訂起迄日改帶 from／to", async () => {
    const user = userEvent.setup();
    const fetchImpl = renderPage({ [REPORT]: () => respond(reportData()) });
    await screen.findByText("新系統開發");

    await user.selectOptions(screen.getByLabelText("日期區間"), "上個月");
    await waitFor(() => expect(lastParams(fetchImpl).get("range")).toBe("last_month"));
    expect(lastParams(fetchImpl).has("from")).toBe(false);

    await screen.findByRole("option", { name: "財務部" });
    await user.selectOptions(screen.getByLabelText("部門"), "財務部");
    await waitFor(() => expect(lastParams(fetchImpl).get("department_id")).toBe("d-2"));
    expect(lastParams(fetchImpl).get("range")).toBe("last_month");

    await user.selectOptions(screen.getByLabelText("日期區間"), "不限");
    await waitFor(() => expect(lastParams(fetchImpl).get("range")).toBe("all"));

    await user.selectOptions(screen.getByLabelText("日期區間"), "自訂");
    fireEvent.change(screen.getByLabelText("起日"), { target: { value: "2026-11-01" } });
    await waitFor(() => expect(lastParams(fetchImpl).get("from")).toBe("2026-11-01"));
    expect(lastParams(fetchImpl).has("range")).toBe(false);
  });

  it("報表沒有 date_field／department_field：不顯示對應的篩選控制項", async () => {
    renderPage({
      [REPORT]: () =>
        respond(reportData({ parameters: { ...reportData().parameters, date_field: null, department_field: null } })),
    }, { ...manifest, reports: [{ ...manifest.reports![0]!, parameters: undefined }] });
    await screen.findByText("新系統開發");
    expect(screen.queryByLabelText("日期區間")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("部門")).not.toBeInTheDocument();
  });

  it("table 型別分頁：下一頁帶 page=2", async () => {
    const user = userEvent.setup();
    const fetchImpl = renderPage({ [REPORT]: () => respond(reportData(), metaOf({ total: 120 })) });
    await screen.findByText("新系統開發");
    expect(screen.getByText(/共/)).toHaveTextContent("共 120 列・第 1／3 頁");
    await user.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(lastParams(fetchImpl).get("page")).toBe("2"));
  });

  it("truncated：顯示超過上限的提示", async () => {
    renderPage({ [REPORT]: () => respond(reportData(), metaOf({ truncated: true, max_rows: 5000, total: 5000 })) });
    expect(await screen.findByText("資料超過上限 5000 列，只顯示前 5000 列")).toBeInTheDocument();
  });

  it("沒有資料：顯示空狀態", async () => {
    renderPage({ [REPORT]: () => respond(reportData({ rows: [] }), metaOf({ total: 0 })) });
    expect(await screen.findByText("這個條件下沒有資料")).toBeInTheDocument();
  });

  it("圖表型別非 table：用 page_size=1000 取全部，圖下面同時列出資料表", async () => {
    const fetchImpl = renderPage(
      { [REPORT]: () => respond(reportData({ chart: { type: "bar", measure: "total", category: "category", series: null } })) },
      { ...manifest, reports: [{ ...manifest.reports![0]!, chart: { type: "bar", measure: "total" } }] },
    );
    const chart = await screen.findByRole("img", { name: /各分類需求（長條圖/ });
    expect(within(chart).getAllByTestId("bar")).toHaveLength(3);
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(requestsTo(fetchImpl, "GET", "/reports/by_category")[0]!.url.searchParams.get("page_size")).toBe("1000");
    expect(screen.queryByRole("button", { name: "下一頁" })).not.toBeInTheDocument();
  });

  it("manifest 沒有 reports：回應是 bar 時改用 page_size=1000 重新查詢", async () => {
    const fetchImpl = renderPage(
      { [REPORT]: () => respond(reportData({ chart: { type: "bar", measure: "total", category: "category", series: null } })) },
      { ...manifest, reports: undefined },
    );
    await screen.findByRole("img", { name: /長條圖/ });
    await waitFor(() => expect(lastParams(fetchImpl).get("page_size")).toBe("1000"));
  });

  it("匯出 Excel：呼叫 export（帶目前篩選、不帶分頁），用 Content-Disposition 的檔名觸發下載", async () => {
    const user = userEvent.setup();
    const fetchImpl = renderPage({
      [REPORT]: () => respond(reportData()),
      [EXPORT]: () =>
        new Response("xlsx-bytes", {
          status: 200,
          headers: {
            "Content-Disposition": `attachment; filename="by_category_20261228.xlsx"; filename*=UTF-8''%E5%90%84%E5%88%86%E9%A1%9E.xlsx`,
          },
        }),
    });
    await screen.findByText("新系統開發");
    await user.selectOptions(screen.getByLabelText("日期區間"), "上個月");
    await waitFor(() => expect(lastParams(fetchImpl).get("range")).toBe("last_month"));
    await user.click(screen.getByRole("button", { name: "匯出 Excel" }));

    await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(1));
    const params = lastParams(fetchImpl, "/reports/by_category/export");
    expect(params.get("format")).toBe("xlsx");
    expect(params.get("range")).toBe("last_month");
    expect(params.has("page")).toBe(false);
    expect(params.has("page_size")).toBe(false);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    const link = clickSpy.mock.contexts[0] as HTMLAnchorElement;
    expect(link.download).toBe("各分類.xlsx");
  });

  it("匯出下載中按鈕 disabled", async () => {
    const user = userEvent.setup();
    let release: (response: Response) => void = () => {};
    renderPage({
      [REPORT]: () => respond(reportData()),
      [EXPORT]: () => new Promise<Response>((resolve) => (release = resolve)) as unknown as Response,
    });
    await screen.findByText("新系統開發");
    await user.click(screen.getByRole("button", { name: "匯出 PDF" }));
    expect(await screen.findByRole("button", { name: "匯出中…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "匯出 Excel" })).toBeDisabled();
    release(new Response("pdf", { status: 200 }));
    await waitFor(() => expect(screen.getByRole("button", { name: "匯出 PDF" })).toBeEnabled());
  });

  it("匯出 413／504：顯示清楚的中文提示", async () => {
    const user = userEvent.setup();
    let status = 413;
    renderPage({
      [REPORT]: () => respond(reportData()),
      [EXPORT]: () =>
        jsonResponse(apiFail(status === 413 ? "REPORT_TOO_LARGE" : "REPORT_TIMEOUT", "x"), status),
    });
    await screen.findByText("新系統開發");
    await user.click(screen.getByRole("button", { name: "匯出 Excel" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("報表資料量太大，無法匯出");
    status = 504;
    await user.click(screen.getByRole("button", { name: "匯出 PDF" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("報表匯出逾時"));
    expect(createObjectURL).not.toHaveBeenCalled();
  });

  it("載入 403：顯示沒有權限；504：顯示逾時提示（篩選列仍在，可以調整後重試）", async () => {
    const user = userEvent.setup();
    let calls = 0;
    renderPage({
      [REPORT]: () => {
        calls += 1;
        return calls === 1
          ? jsonResponse(apiFail("FORBIDDEN", "你沒有這份報表的權限"), 403)
          : jsonResponse(apiFail("REPORT_TIMEOUT", "query timeout"), 504);
      },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("沒有權限：你沒有這份報表的權限");
    await user.selectOptions(screen.getByLabelText("日期區間"), "今年");
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("報表查詢逾時"));
  });
});

describe("ReportChart", () => {
  const chartOf = (chart: RuntimeReportData["chart"], extra: Partial<RuntimeReportData> = {}) =>
    reportData({ chart, ...extra });

  it("bar：長條寬度依比例；有 series 時同一類別多條並有圖例", () => {
    const seriesColumns: RuntimeReportData["columns"] = [
      { key: "category", label: "分類", kind: "group", type: "enum" },
      { key: "state", label: "狀態", kind: "group", type: "state" },
      { key: "total", label: "件數", kind: "measure", type: "integer" },
    ];
    const seriesRows = [
      [cell("a", "甲"), cell("draft", "草稿"), cell(10)],
      [cell("a", "甲"), cell("closed", "已結案"), cell(5)],
      [cell("b", "乙"), cell("draft", "草稿"), cell(20)],
    ];
    render(
      <ReportChart
        data={chartOf({ type: "bar", measure: "total", category: "category", series: "state" }, { columns: seriesColumns, rows: seriesRows })}
      />,
    );
    const widths = screen.getAllByTestId("bar").map((bar) => (bar as HTMLElement).style.width);
    expect(widths).toEqual(["50%", "25%", "100%"]);
    const legend = screen.getByRole("list", { name: "圖例" });
    expect(legend).toHaveTextContent("草稿");
    expect(legend).toHaveTextContent("已結案");
  });

  it("line：每個 series 一條 polyline、各點有 title tooltip、標出 0 與最大值", () => {
    const lineColumns: RuntimeReportData["columns"] = [
      { key: "month", label: "月份", kind: "group", type: "date" },
      { key: "state", label: "狀態", kind: "group", type: "state" },
      { key: "total", label: "件數", kind: "measure", type: "integer" },
    ];
    const lineRows = [
      [cell("2026-10", "2026-10"), cell("draft", "草稿"), cell(3)],
      [cell("2026-11", "2026-11"), cell("draft", "草稿"), cell(8)],
      [cell("2026-10", "2026-10"), cell("closed", "已結案"), cell(1)],
      [cell("2026-11", "2026-11"), cell("closed", "已結案"), cell(2)],
    ];
    const { container } = render(
      <ReportChart
        data={chartOf({ type: "line", measure: "total", category: "month", series: "state" }, { columns: lineColumns, rows: lineRows })}
      />,
    );
    expect(screen.getByRole("img", { name: /折線圖/ })).toBeInTheDocument();
    expect(container.querySelectorAll("polyline")).toHaveLength(2);
    expect(container.querySelectorAll("circle title")).toHaveLength(4);
    expect(container.querySelector("circle title")).toHaveTextContent("2026-10・草稿：3");
    const text = Array.from(container.querySelectorAll("svg text")).map((node) => node.textContent);
    expect(text).toEqual(expect.arrayContaining(["0", "8", "2026-10", "2026-11"]));
    expect(screen.getByRole("list", { name: "圖例" })).toHaveTextContent("已結案");
  });

  it("line：最後一個 X 軸標籤留得下，不超出 viewBox（#162）", () => {
    const months = ["2026年度第一季度營運", "2026年度第二季度營運", "2026年度第三季度營運"];
    const columnsOf: RuntimeReportData["columns"] = [
      { key: "month", label: "季度", kind: "group", type: "string" },
      { key: "total", label: "件數", kind: "measure", type: "integer" },
    ];
    const { container } = render(
      <ReportChart
        data={chartOf(
          { type: "line", measure: "total", category: "month", series: null },
          { columns: columnsOf, rows: months.map((month, index) => [cell(month, month), cell(index + 1)]) },
        )}
      />,
    );
    const width = Number(container.querySelector("svg")!.getAttribute("viewBox")!.split(" ")[2]);
    const last = Array.from(container.querySelectorAll("svg text")).at(-1)!;
    // 標籤置中對齊：右半邊（全形字，每字約等於字級）不可超出右緣
    const half = (last.textContent!.length * Number(last.getAttribute("font-size"))) / 2;
    expect(last.textContent).toMatch(/…$/);
    expect(Number(last.getAttribute("x")) + half).toBeLessThanOrEqual(width);
  });

  it("pie：切片數量、百分比與圖例（類別、數值）", () => {
    const { container } = render(<ReportChart data={chartOf({ type: "pie", measure: "total", category: "category", series: null })} />);
    expect(container.querySelectorAll('[data-testid="pie-slice"]')).toHaveLength(3);
    const legend = screen.getByRole("list", { name: "圖例" });
    expect(within(legend).getByText("新系統開發")).toBeInTheDocument();
    expect(within(legend).getByText("70.6%")).toBeInTheDocument();
    expect(within(legend).getByText("12")).toBeInTheDocument();
  });

  it("number：數字卡用 measure 欄位格式化（decimal 不轉浮點數）", () => {
    render(
      <ReportChart
        data={chartOf(
          { type: "number", measure: "hours", category: null, series: null },
          { rows: [[cell("1234567.50")]], columns: [columns[2]!].map((column) => ({ ...column, key: "hours" })) },
        )}
      />,
    );
    // 單欄 rows 只有一格，measure 是第 0 欄
    expect(screen.getByTestId("report-number")).toHaveTextContent("工時合計1,234,567.5");
  });

  it("table 型別不畫圖", () => {
    const { container } = render(<ReportChart data={chartOf({ type: "table", measure: null, category: null, series: null })} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("Dashboard 的 report widget", () => {
  const dashPage: Dsl.DashboardPage = { code: "overview", type: "dashboard", title: "需求總覽", dashboard: "board" };
  const dashRoute = `GET ${RT}/dashboards/board`;
  const widgetData = {
    success: true,
    data: {
      code: "board",
      name: "總覽",
      generated_at: "2026-12-28T03:00:00+00:00",
      widgets: [{ code: "cat_chart", type: "report", title: "分類分布", report: "by_category" }],
    },
    meta: {},
  };

  it("對 report widget 另外呼叫報表 API（不帶日期參數）並畫圖；manifest 有 report 頁才有「開啟報表」", async () => {
    const fetchImpl = routedFetch({
      [dashRoute]: () => jsonResponse(widgetData),
      [REPORT]: () => respond(reportData({ chart: { type: "bar", measure: "total", category: "category", series: null } }), metaOf({ page_size: 1000 })),
    });
    render(
      <RuntimeDashboardPage code="it_request" manifest={manifest} page={dashPage} title="需求總覽" clientOptions={clientOptions(fetchImpl)} />,
    );
    const widget = await screen.findByTestId("widget-cat_chart");
    expect(await within(widget).findByRole("img", { name: /長條圖/ })).toBeInTheDocument();
    const params = requestsTo(fetchImpl, "GET", "/reports/by_category")[0]!.url.searchParams;
    expect(params.has("range")).toBe(false);
    expect(params.get("page_size")).toBe("1000");
    expect(within(widget).getByRole("link", { name: "開啟報表" })).toHaveAttribute("href", "/apps/it_request/category_report");
  });

  it("manifest 沒有對應的 report 頁：不顯示連結", async () => {
    const fetchImpl = routedFetch({
      [REPORT]: () => respond(reportData({ chart: { type: "number", measure: "total", category: null, series: null } })),
    });
    render(
      <ReportWidget
        code="it_request"
        manifest={baseManifest}
        widget={{ code: "cat_chart", type: "report", title: "分類分布", report: "by_category" }}
        clientOptions={clientOptions(fetchImpl)}
      />,
    );
    expect(await screen.findByTestId("report-number")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "開啟報表" })).not.toBeInTheDocument();
  });

  it("報表載入失敗：卡片顯示錯誤，不影響其他 widget", async () => {
    const fetchImpl = routedFetch({
      [REPORT]: () => jsonResponse(apiFail("FORBIDDEN", "不可看"), 403),
    });
    render(
      <ReportWidget
        code="it_request"
        manifest={manifest}
        widget={{ code: "cat_chart", type: "report", title: "分類分布", report: "by_category" }}
        clientOptions={clientOptions(fetchImpl)}
      />,
    );
    expect(await screen.findByText(/沒有權限：不可看/)).toBeInTheDocument();
  });
});
