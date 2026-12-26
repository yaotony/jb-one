import type { RuntimeManifest } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, apiOk, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import { emptyApprovals, listResponse, makeRecord, manifest as base, RT } from "@/test/runtime-fixtures";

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
  ],
  pages: [...base.pages, { code: "report", type: "dashboard", title: "統計報表", dashboard: "overview" }],
};

const RECORDS = `${RT}/entities/work_request/records`;

/** manifest 用傳入的回應；其他請求（列表、記錄）依路徑回應。 */
function render_(response: () => Response | Promise<Response>, pageCode?: string, recordId?: string) {
  const fetchImpl = vi.fn(async (url: string) => {
    if (url.includes("/manifest")) return response();
    if (url.includes(`${RECORDS}/r-1/history`)) return jsonResponse(apiOk([]));
    if (url.includes(`${RECORDS}/r-1/approvals`)) return jsonResponse(apiOk(emptyApprovals));
    if (url.includes(`${RT}/dashboards/overview`)) {
      return jsonResponse(
        apiOk({
          code: "overview",
          name: "總覽",
          generated_at: "2026-12-26T03:00:00+00:00",
          widgets: [{ code: "total", type: "count", title: "需求總數", entity: "work_request", value: 0 }],
        }),
      );
    }
    if (url.includes(`${RECORDS}/r-1`)) return jsonResponse(apiOk(makeRecord()));
    return listResponse([]);
  }) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
  render(<RuntimeShell code="it_request" pageCode={pageCode} recordId={recordId} clientOptions={clientOptions(fetchImpl)} />);
  return fetchImpl;
}

describe("RuntimeShell", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("渲染測試環境條、應用名稱與選單（群組標題、連結 /apps/{code}/{page}）", async () => {
    render_(() => jsonResponse(apiOk(manifest)));

    const nav = await screen.findByRole("navigation", { name: "應用選單" });
    expect(within(nav).getByText("需求管理")).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "需求單" })).toHaveAttribute("href", "/apps/it_request/request_list");
    expect(within(nav).getByRole("link", { name: "新增需求" })).toHaveAttribute("href", "/apps/it_request/request_form");
    expect(within(nav).getByRole("link", { name: "報表" })).toHaveAttribute("href", "/apps/it_request/report");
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
    expect(fetchImpl.mock.calls.some(([url]) => String(url).includes(`${RECORDS}/r-1?env=test`))).toBe(true);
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
    expect(fetchImpl.mock.calls.some(([url]) => String(url).includes(`${RT}/dashboards/overview?env=test`))).toBe(true);
    expect(screen.getByRole("link", { name: "報表" })).toHaveAttribute("aria-current", "page");
  });

  it("網址第一段是實體代碼（我的待簽的連結）：改用該實體的明細頁", async () => {
    render_(() => jsonResponse(apiOk(manifest)), "work_request", "r-1");
    expect(await screen.findByRole("heading", { level: 1, name: /申請新電腦/ })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "基本資料" })).toBeInTheDocument();
  });

  it("指定的 page 不在選單也不在頁面清單：顯示找不到頁面", async () => {
    render_(() => jsonResponse(apiOk(manifest)), "nope");
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個頁面");
  });

  it("請求 runtime manifest，帶 env=test 與 Authorization", async () => {
    const fetchImpl = render_(() => jsonResponse(apiOk(manifest)));
    await screen.findByRole("navigation", { name: "應用選單" });
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toContain("/runtime/apps/it_request/manifest?env=test");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer test-token");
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
