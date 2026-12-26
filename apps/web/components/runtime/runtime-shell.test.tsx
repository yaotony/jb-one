import type { RuntimeManifest } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, apiOk, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";

import { RuntimeShell } from "./runtime-shell";

const manifest: RuntimeManifest = {
  app: { code: "it_request", name: "IT 需求單", description: null },
  environment: "test",
  version: { id: "v-2", version: 2, dsl_version: "1.0" },
  user: { id: "u-1", roles: [{ code: "applicant", name: "申請人" }] },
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
  pages: [
    { code: "request_list", type: "list", title: "需求單列表", entity: "request", columns: ["title"] },
    { code: "request_form", type: "form", title: "新增需求單", entity: "request", sections: [] },
    { code: "report", type: "dashboard", title: "統計報表", dashboard: "overview" },
  ],
  entities: [],
  dashboards: [],
};

function render_(response: () => Response | Promise<Response>, pageCode?: string) {
  const fetchImpl = vi.fn(async () => response()) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
  render(<RuntimeShell code="it_request" pageCode={pageCode} clientOptions={clientOptions(fetchImpl)} />);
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

  it("沒有指定 page：顯示第一個可見頁的標題與「此頁面將在後續版本提供」", async () => {
    render_(() => jsonResponse(apiOk(manifest)));
    expect(await screen.findByRole("heading", { level: 1, name: "需求單列表" })).toBeInTheDocument();
    expect(screen.getByText("此頁面將在後續版本提供")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "需求單" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "報表" })).not.toHaveAttribute("aria-current");
  });

  it("指定 page：顯示該頁，選單標示目前頁", async () => {
    render_(() => jsonResponse(apiOk(manifest)), "report");
    expect(await screen.findByRole("heading", { level: 1, name: "統計報表" })).toBeInTheDocument();
    expect(screen.getByText("此頁面將在後續版本提供")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "報表" })).toHaveAttribute("aria-current", "page");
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
