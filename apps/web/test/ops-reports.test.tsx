import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ReportsRoute from "@/app/ops/reports/page";

import { fail, mockApi, ok } from "./admin-helpers";
import { report, reportDetail } from "./ops-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/ops/reports" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: "u-me", permissions }, signOut: async () => {} }),
}));

const READER = ["ops.overview.read", "ops.reports.read"];
const MANAGER = [...READER, "ops.reports.manage"];

const listOf = (...items: ReturnType<typeof report>[]) => ok(items, { page: 1, page_size: 20, total: items.length });

describe("維運報告頁 /ops/reports", () => {
  beforeEach(() => {
    permissions = [...READER];
  });

  it("列出報告：期間、關鍵數字、產生方式與 AI 摘要狀態；分頁籤含維運報告", async () => {
    mockApi({
      "GET /api/v1/ops/reports": () =>
        listOf(
          report(),
          report({
            id: "rep-2",
            period_type: "monthly",
            title: "維運月報 2026 年 10 月",
            generated_by: "user",
            headline: { availability_percent: null, incident_total: null, cost_twd: null, ai_summary: "disabled" },
          }),
        ),
    });
    render(<ReportsRoute />);

    expect(screen.getByRole("heading", { level: 1, name: "維運報告" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "維運中心分頁" });
    expect(within(tabs).getAllByRole("link").map((a) => a.textContent)).toEqual(["系統監控", "維運報告"]);
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/ops/reports");

    const row = await screen.findByTestId("report-rep-1");
    expect(row).toHaveTextContent("維運週報 2026-11-02 ～ 2026-11-08");
    expect(row).toHaveTextContent("99.95%");
    expect(row).toHaveTextContent("NT$1,234.5");
    expect(row).toHaveTextContent("排程");
    expect(row).toHaveTextContent("有 AI 摘要");
    const manual = screen.getByTestId("report-rep-2");
    expect(manual).toHaveTextContent("手動");
    expect(manual).toHaveTextContent("AI 摘要關閉");
    expect(manual).toHaveTextContent("—");
  });

  it("線上閱讀：Markdown 渲染成標題、表格與強調", async () => {
    mockApi({
      "GET /api/v1/ops/reports": () => listOf(report()),
      "GET /api/v1/ops/reports/rep-1": () => ok(reportDetail()),
    });
    render(<ReportsRoute />);
    await userEvent.click(await screen.findByRole("button", { name: "閱讀：維運週報 2026-11-02 ～ 2026-11-08" }));

    const content = await screen.findByTestId("report-content");
    expect(within(content).getByRole("heading", { level: 2, name: "關鍵指標" })).toBeInTheDocument();
    const table = within(content).getByRole("table");
    expect(within(table).getByText("異常數")).toBeInTheDocument();
    expect(within(table).getByText("5")).toBeInTheDocument();
    expect(content.querySelector("strong")).toHaveTextContent("加粗");
  });

  it("下載 PDF：帶 Bearer 取回檔案並觸發下載；失敗顯示訊息", async () => {
    const created = vi.fn(() => "blob:report");
    const revoked = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: created, revokeObjectURL: revoked }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const { calls } = mockApi({
      "GET /api/v1/ops/reports": () => listOf(report()),
      "GET /api/v1/ops/reports/rep-1": () => ok(reportDetail()),
      "GET /api/v1/ops/reports/rep-1/pdf": () => new Response(new Blob(["%PDF-1.4"]), { status: 200 }),
    });
    render(<ReportsRoute />);
    await userEvent.click(await screen.findByRole("button", { name: /^閱讀：/ }));
    await userEvent.click(await screen.findByRole("button", { name: "下載 PDF" }));

    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(created).toHaveBeenCalledTimes(1);
    expect(revoked).toHaveBeenCalledWith("blob:report");
    expect(calls.map((c) => c.key)).toContain("GET /api/v1/ops/reports/rep-1/pdf");

    mockApi({
      "GET /api/v1/ops/reports": () => listOf(report()),
      "GET /api/v1/ops/reports/rep-1": () => ok(reportDetail()),
      "GET /api/v1/ops/reports/rep-1/pdf": () => new Response("x", { status: 403 }),
    });
    await userEvent.click(screen.getByRole("button", { name: "下載 PDF" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("沒有權限下載這份報告");
    click.mockRestore();
    vi.unstubAllGlobals();
  });

  it("沒有 ops.reports.manage 看不到手動產生；有權限時可指定期間產生並顯示新報告", async () => {
    mockApi({ "GET /api/v1/ops/reports": () => listOf(report()) });
    const { unmount } = render(<ReportsRoute />);
    await screen.findByTestId("report-rep-1");
    expect(screen.queryByRole("form", { name: "手動產生報告" })).not.toBeInTheDocument();
    unmount();

    permissions = [...MANAGER];
    let generated: unknown = null;
    mockApi({
      "GET /api/v1/ops/reports": () => listOf(report()),
      "POST /api/v1/ops/reports/generate": ({ body }) => {
        generated = JSON.parse(body ?? "{}");
        return ok(reportDetail({ id: "rep-9", title: "維運週報 手動", generated_by: "user" }), {}, 201);
      },
      "GET /api/v1/ops/reports/rep-9": () => ok(reportDetail({ id: "rep-9", title: "維運週報 手動" })),
    });
    render(<ReportsRoute />);
    const form = await screen.findByRole("form", { name: "手動產生報告" });
    await userEvent.type(within(form).getByLabelText("起始日期"), "2026-11-02");
    await userEvent.type(within(form).getByLabelText(/結束日期/), "2026-11-08");
    await userEvent.click(within(form).getByRole("checkbox", { name: "加上 AI 摘要與建議" }));
    await userEvent.click(within(form).getByRole("button", { name: "手動產生" }));

    expect(await screen.findByTestId("report-content")).toBeInTheDocument();
    expect(generated).toEqual({
      period_type: "weekly",
      period_start: "2026-11-02",
      period_end: "2026-11-08",
      ai_summary: false,
    });
  });

  it("產生失敗顯示後端訊息", async () => {
    permissions = [...MANAGER];
    mockApi({
      "GET /api/v1/ops/reports": () => listOf(),
      "POST /api/v1/ops/reports/generate": () => fail(422, "VALIDATION_ERROR", "起始日期不可是未來"),
    });
    render(<ReportsRoute />);
    expect(await screen.findByText("還沒有維運報告")).toBeInTheDocument();
    const form = screen.getByRole("form", { name: "手動產生報告" });
    await userEvent.type(within(form).getByLabelText("起始日期"), "2999-01-01");
    await userEvent.click(within(form).getByRole("button", { name: "手動產生" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("起始日期不可是未來");
  });

  it("沒有 ops.reports.read 顯示沒有權限", () => {
    permissions = ["ops.overview.read"];
    render(<ReportsRoute />);
    expect(screen.getByText("沒有權限檢視維運報告")).toBeInTheDocument();
  });
});
