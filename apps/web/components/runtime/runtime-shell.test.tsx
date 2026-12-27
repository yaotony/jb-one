import type { RuntimeManifest } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, apiOk, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import { emptyApprovals, listResponse, makeRecord, manifest as base, RT_TEST } from "@/test/runtime-fixtures";

import { RuntimeShell } from "./runtime-shell";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));

const manifest: RuntimeManifest = {
  ...base,
  menu: [
    {
      type: "group",
      name: "需求管理",
      children: [
        { type: "page", name: "需求單", page: "request_list" },
        { type: "page", name: "新增需求", page: "request_form" },
      ],
    },
    { type: "page", name: "報表", page: "report" },
    { type: "page", name: "分類報表", page: "category_report" },
  ],
  pages: [
    ...base.pages,
    { code: "report", type: "dashboard", title: "統計報表", dashboard: "overview" },
    { code: "category_report", type: "report", title: "分類報表", report: "by_category" },
  ],
};

const RECORDS = `${RT_TEST}/entities/work_request/records`;

/** manifest 用傳入的回應；其他請求（列表、記錄）依路徑回應。 */
function render_(
  response: () => Response | Promise<Response>,
  pageCode?: string,
  recordId?: string,
  environment: "test" | "production" = "test",
) {
  const fetchImpl = vi.fn(async (url: string) => {
    if (url.includes("/manifest")) return response();
    if (url.includes(`${RECORDS}/r-1/history`)) return jsonResponse(apiOk([]));
    if (url.includes(`${RECORDS}/r-1/approvals`)) return jsonResponse(apiOk(emptyApprovals));
    if (url.includes(`${RT_TEST}/dashboards/overview`)) {
      return jsonResponse(
        apiOk({
          code: "overview",
          name: "總覽",
          generated_at: "2026-12-26T03:00:00+00:00",
          widgets: [{ code: "total", type: "count", title: "需求總數", entity: "work_request", value: 0 }],
        }),
      );
    }
    if (url.includes(`${RT_TEST}/reports/by_category`)) {
      return jsonResponse({
        success: true,
        data: {
          code: "by_category",
          name: "各分類需求",
          description: null,
          entity: { code: "work_request", name: "需求單" },
          kind: "aggregate",
          chart: { type: "table", measure: "total", category: "category", series: null },
          parameters: { date_field: null, department_field: null, default_range: null, from: null, to: null, range: null, department: null },
          columns: [
            { key: "category", label: "分類", kind: "group", type: "enum" },
            { key: "total", label: "件數", kind: "measure", type: "integer" },
          ],
          rows: [[{ value: "report", label: "報表需求" }, { value: 7, label: null }]],
          generated_at: "2026-12-28T03:00:00+00:00",
        },
        meta: { total: 1, truncated: false, max_rows: 5000, page: 1, page_size: 50 },
      });
    }
    if (url.includes(`${RECORDS}/r-1`)) return jsonResponse(apiOk(makeRecord()));
    return listResponse([]);
  }) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
  render(<RuntimeShell code="it_request" environment={environment} pageCode={pageCode} recordId={recordId} clientOptions={clientOptions(fetchImpl)} />);
  return fetchImpl;
}

describe("RuntimeShell", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("測試環境：渲染警示條、應用名稱與選單（群組標題、連結 /apps/{code}/test/{page}）", async () => {
    render_(() => jsonResponse(apiOk(manifest)));

    const nav = await screen.findByRole("navigation", { name: "應用選單" });
    expect(within(nav).getByText("需求管理")).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "需求單" })).toHaveAttribute("href", "/apps/it_request/test/request_list");
    expect(within(nav).getByRole("link", { name: "新增需求" })).toHaveAttribute("href", "/apps/it_request/test/request_form");
    expect(within(nav).getByRole("link", { name: "報表" })).toHaveAttribute("href", "/apps/it_request/test/report");
    expect(within(screen.getByRole("complementary", { name: "應用導覽" })).getByText("IT 需求單")).toBeInTheDocument();

    const bar = screen.getByRole("note", { name: "測試環境提示" });
    expect(bar).toHaveTextContent("測試環境・資料可能被重設");
    expect(within(bar).getByRole("link", { name: "回到 JB One" })).toHaveAttribute("href", "/applications");
  });

  it("沒有指定 page：顯示第一個可見頁（list 頁）的標題與內容", async () => {
    render_(() => jsonResponse(apiOk(manifest)));
    expect(await screen.findByRole("heading", { level: 1, name: "需求單列表" })).toBeInTheDocument();
    expect(await screen.findByText("目前沒有資料")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "需求單" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "報表" })).not.toHaveAttribute("aria-current");
  });

  it("form 頁：渲染新增表單", async () => {
    render_(() => jsonResponse(apiOk(manifest)), "request_form");
    expect(await screen.findByRole("heading", { level: 1, name: "提出需求" })).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "提出需求" })).toBeInTheDocument();
    expect(screen.getByText(/申請人：王小明/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "新增需求" })).toHaveAttribute("aria-current", "page");
  });

  it("form 頁帶記錄 id：編輯模式，載入該筆記錄", async () => {
    const fetchImpl = render_(() => jsonResponse(apiOk(manifest)), "request_form", "r-1");
    expect(await screen.findByDisplayValue("申請新電腦")).toBeInTheDocument();
    expect(fetchImpl.mock.calls.some(([url]) => String(url).includes(`${RECORDS}/r-1`))).toBe(true);
  });

  it("detail 頁帶記錄 id：渲染明細；選單的 active 只看頁面代碼", async () => {
    render_(() => jsonResponse(apiOk(manifest)), "request_detail", "r-1");
    expect(await screen.findByRole("heading", { level: 1, name: /申請新電腦/ })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "基本資料" })).toBeInTheDocument();
  });

  it("detail 頁沒有 id：請從列表選擇一筆資料", async () => {
    render_(() => jsonResponse(apiOk(manifest)), "request_detail");
    expect(await screen.findByRole("alert")).toHaveTextContent("請從列表選擇一筆資料");
    expect(screen.getByRole("heading", { level: 1, name: "需求單明細" })).toBeInTheDocument();
  });

  it("dashboard 頁：依 DSL 的 dashboard 代碼載入統計，選單標示目前頁", async () => {
    const fetchImpl = render_(() => jsonResponse(apiOk(manifest)), "report");
    expect(await screen.findByRole("heading", { level: 1, name: "統計報表" })).toBeInTheDocument();
    expect(await screen.findByTestId("widget-total")).toHaveTextContent("0");
    expect(fetchImpl.mock.calls.some(([url]) => String(url).includes(`${RT_TEST}/dashboards/overview`))).toBe(true);
    expect(screen.getByRole("link", { name: "報表" })).toHaveAttribute("aria-current", "page");
  });

  it("report 頁：依 DSL 的 report 代碼查詢報表並顯示表格", async () => {
    const fetchImpl = render_(() => jsonResponse(apiOk(manifest)), "category_report");
    expect(await screen.findByRole("heading", { level: 1, name: "分類報表" })).toBeInTheDocument();
    expect(await screen.findByText("報表需求")).toBeInTheDocument();
    expect(fetchImpl.mock.calls.some(([url]) => String(url).includes(`${RT_TEST}/reports/by_category`))).toBe(true);
  });

  it("指定的 page 不在選單也不在頁面清單：顯示找不到頁面", async () => {
    render_(() => jsonResponse(apiOk(manifest)), "nope");
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個頁面");
  });

  it("測試環境請求 /runtime/test 的 manifest（不帶 env），帶 Authorization", async () => {
    const fetchImpl = render_(() => jsonResponse(apiOk(manifest)));
    await screen.findByRole("navigation", { name: "應用選單" });
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toContain("/runtime/test/apps/it_request/manifest");
    expect(url).not.toContain("env=");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer test-token");
  });

  it("正式環境：低調的環境標示（不是警示條）、選單連結 /apps/{code}/{page}、打 /runtime/prod", async () => {
    const fetchImpl = render_(() => jsonResponse(apiOk(manifest)), undefined, undefined, "production");

    const nav = await screen.findByRole("navigation", { name: "應用選單" });
    expect(within(nav).getByRole("link", { name: "需求單" })).toHaveAttribute("href", "/apps/it_request/request_list");
    expect(within(nav).getByRole("link", { name: "報表" })).toHaveAttribute("href", "/apps/it_request/report");

    const bar = screen.getByRole("note", { name: "環境標示" });
    expect(bar).toHaveTextContent("正式環境");
    expect(bar).not.toHaveTextContent("資料可能被重設");
    expect(bar.className).not.toContain("warn");
    expect(within(bar).getByRole("link", { name: "回到 JB One" })).toHaveAttribute("href", "/applications");
    expect(screen.queryByRole("note", { name: "測試環境提示" })).not.toBeInTheDocument();

    const urls = fetchImpl.mock.calls.map(([url]) => String(url));
    expect(urls[0]).toContain("/runtime/prod/apps/it_request/manifest");
    expect(urls.some((url) => url.includes("/runtime/prod/apps/it_request/entities/work_request/records"))).toBe(true);
    expect(urls.some((url) => url.includes("/runtime/test/"))).toBe(false);
  });

  it("正式環境：列表的新增與點列連結不帶 /test", async () => {
    render_(() => jsonResponse(apiOk(manifest)), undefined, undefined, "production");
    expect(await screen.findByRole("link", { name: "新增" })).toHaveAttribute("href", "/apps/it_request/request_form");
  });

  it("測試環境：列表的新增連結帶 /test", async () => {
    render_(() => jsonResponse(apiOk(manifest)));
    expect(await screen.findByRole("link", { name: "新增" })).toHaveAttribute("href", "/apps/it_request/test/request_form");
  });

  it("403：你沒有這個應用的使用權限", async () => {
    render_(() => jsonResponse(apiFail("APP_ACCESS_DENIED", "你沒有這個應用的使用權限"), 403));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("你沒有這個應用的使用權限");
    expect(alert).toHaveTextContent("請聯絡應用負責人指派應用角色");
    expect(screen.getByRole("note", { name: "測試環境提示" })).toBeInTheDocument();
  });

  it("404 APP_NOT_DEPLOYED：這個應用還沒有部署到測試環境", async () => {
    render_(() => jsonResponse(apiFail("APP_NOT_DEPLOYED", "這個應用還沒有部署到測試環境"), 404));
    expect(await screen.findByRole("alert")).toHaveTextContent("這個應用還沒有部署到測試環境");
  });

  it("正式環境 404 APP_NOT_DEPLOYED：這個應用尚未發布，並提供 /apps/{code}/test 的連結", async () => {
    render_(
      () => jsonResponse(apiFail("APP_NOT_DEPLOYED", "這個應用還沒有發布到正式環境"), 404),
      undefined,
      undefined,
      "production",
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("這個應用尚未發布");
    expect(alert).toHaveTextContent("發布後才能在這裡使用");
    expect(alert).toHaveTextContent("Project 成員驗收用");
    expect(within(alert).getByRole("link", { name: "開啟測試環境" })).toHaveAttribute("href", "/apps/it_request/test");
    expect(screen.getByRole("note", { name: "環境標示" })).toHaveTextContent("正式環境");
  });

  it("正式環境 404 APP_NOT_FOUND：維持找不到這個應用", async () => {
    render_(() => jsonResponse(apiFail("APP_NOT_FOUND", "找不到這個應用"), 404), undefined, undefined, "production");
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個應用");
  });

  it("404 APP_NOT_FOUND：找不到這個應用", async () => {
    render_(() => jsonResponse(apiFail("APP_NOT_FOUND", "找不到這個應用"), 404));
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個應用");
  });

  it("網路錯誤：無法連線到應用執行服務", async () => {
    render_(() => {
      throw new TypeError("Failed to fetch");
    });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("無法連線到應用執行服務");
    expect(alert).toHaveTextContent("Failed to fetch");
  });
});
