import type { DeploymentDetail, DeploymentListItem } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ApplicationCenterDeploymentsPage from "@/app/applications/deployments/page";
import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeApplication, makeDeployment } from "@/test/application-fixtures";

import { DeploymentsCenter } from "./deployments-center";

let pathname = "/applications/deployments";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));

const page = (total: number, p = 1) => ({ page: p, page_size: 20, total });

function item(over: Partial<DeploymentListItem> = {}): DeploymentListItem {
  return {
    ...makeDeployment(),
    application_id: "a-1",
    application_code: "it_request",
    application_name: "IT 需求單",
    rollback_from_version: null,
    release_request_id: null,
    ...over,
  };
}

const rows: DeploymentListItem[] = [
  item({ id: "d-1", environment: "production", triggered_by: "release", release_request_id: "r-7", version: 3 }),
  item({
    id: "d-2",
    environment: "production",
    version: 2,
    triggered_by: "auto_rollback",
    rollback_from: "v-3",
    rollback_from_version: 3,
    rollback_reason: "健康檢查失敗",
  }),
  item({
    id: "d-3",
    application_id: "a-2",
    application_code: "leave",
    application_name: "請假系統",
    version: 1,
    triggered_by: "user",
    rollback_from: "v-2",
    rollback_from_version: 2,
    rollback_reason: "人工回復：資料有誤",
    status: "failed",
  }),
  item({ id: "d-4", version: 4, triggered_by: "agent" }),
];

const detail: DeploymentDetail = {
  ...makeDeployment({ id: "d-2" }),
  application_id: "a-1",
  plan: { status: "applied", operations: [{ kind: "create_table", target: "t", sql: "CREATE TABLE t ()" }] },
  log: [
    { at: "2026-12-21T03:00:00Z", level: "info", event: "started", message: "開始部署" },
    { at: "2026-12-21T03:01:00Z", level: "error", event: "step_failed:health", message: "健康檢查逾時" },
  ],
};

const routes = () => ({
  "GET /api/v1/applications": () => ok([makeApplication(), makeApplication({ id: "a-2", code: "leave", name: "請假系統" })], page(2)),
  "GET /api/v1/deployments": () => ok(rows, page(rows.length)),
});

describe("部署管理中心 /applications/deployments（P5-f #78）", () => {
  beforeEach(() => {
    pathname = "/applications/deployments";
    vi.unstubAllGlobals();
  });

  it("頁面在應用程式中心分頁裡亮著「部署」", async () => {
    mockApi(routes());
    render(<ApplicationCenterDeploymentsPage />);
    expect(screen.getByRole("heading", { level: 1, name: "部署管理" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "應用程式中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/applications/deployments");
    expect(within(tabs).getByRole("link", { name: "部署" })).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: "部署列表" })).toBeInTheDocument();
  });

  it("列出跨應用的部署：應用、版本、環境、狀態、來源；發布觸發的連到發布申請", async () => {
    mockApi(routes());
    render(<DeploymentsCenter />);
    const table = await screen.findByRole("table", { name: "部署列表" });
    const body = within(table).getAllByRole("row").slice(1);
    expect(body).toHaveLength(4);
    expect(within(body[0]!).getByRole("link", { name: "IT 需求單" })).toHaveAttribute("href", "/applications/a-1");
    expect(within(body[0]!).getByText("v3")).toHaveClass("text-right");
    expect(within(body[0]!).getByText("正式")).toBeInTheDocument();
    expect(within(body[0]!).getByText("發布核准")).toBeInTheDocument();
    expect(within(body[0]!).getByRole("link", { name: "查看申請" })).toHaveAttribute("href", "/applications/releases/r-7");
    expect(within(body[2]!).getByRole("link", { name: "請假系統" })).toHaveAttribute("href", "/applications/a-2");
    expect(within(body[2]!).getByText("部署失敗")).toHaveAttribute("data-tone", "bad");
    expect(within(body[3]!).getByText("AI 任務")).toBeInTheDocument();
    expect(within(body[3]!).queryByRole("link", { name: "查看申請" })).not.toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "分頁" })).toHaveTextContent("第 1 頁，共 4 筆");
  });

  it("回復部署標示「自動回復」或「手動回復」，附原因與切回的版本", async () => {
    mockApi(routes());
    render(<DeploymentsCenter />);
    const table = await screen.findByRole("table", { name: "部署列表" });
    const body = within(table).getAllByRole("row").slice(1);
    expect(within(body[0]!).getByText("部署")).toBeInTheDocument();
    expect(within(body[1]!).getByText("自動回復", { selector: '[data-slot="pill"]' })).toBeInTheDocument();
    expect(body[1]).toHaveTextContent("從 v3 切回");
    expect(body[1]).toHaveTextContent("原因：健康檢查失敗");
    expect(within(body[2]!).getByText("手動回復")).toBeInTheDocument();
    expect(body[2]).toHaveTextContent("原因：人工回復：資料有誤");
  });

  it("篩選：選好條件按「篩選」才送出，帶對應的 query，結束日換成隔天（後端 to 不含）並回到第 1 頁", async () => {
    const api = mockApi(routes());
    const u = userEvent.setup();
    render(<DeploymentsCenter />);
    await screen.findByRole("table", { name: "部署列表" });
    expect(api.calls.filter((c) => c.key === "GET /api/v1/deployments")).toHaveLength(1);

    await u.selectOptions(await screen.findByLabelText("應用"), "a-2");
    await u.selectOptions(screen.getByLabelText("環境"), "production");
    await u.selectOptions(screen.getByLabelText("狀態"), "failed");
    await u.selectOptions(screen.getByLabelText("來源"), "auto_rollback");
    await u.type(screen.getByLabelText("起始日"), "2026-12-01");
    await u.type(screen.getByLabelText("結束日"), "2026-12-31");
    // 還沒按「篩選」：不重新查詢
    expect(api.calls.filter((c) => c.key === "GET /api/v1/deployments")).toHaveLength(1);

    await u.click(screen.getByRole("button", { name: "篩選" }));
    await waitFor(() => expect(api.calls.filter((c) => c.key === "GET /api/v1/deployments")).toHaveLength(2));
    const params = api.calls.filter((c) => c.key === "GET /api/v1/deployments").at(-1)!.url.searchParams;
    expect(Object.fromEntries(params)).toMatchObject({
      application_id: "a-2",
      environment: "production",
      status: "failed",
      triggered_by: "auto_rollback",
      from: "2026-12-01",
      to: "2027-01-01",
      page: "1",
    });
  });

  it("清除：回到沒有篩選的查詢", async () => {
    const api = mockApi(routes());
    const u = userEvent.setup();
    render(<DeploymentsCenter />);
    await screen.findByRole("table", { name: "部署列表" });
    await u.selectOptions(screen.getByLabelText("環境"), "test");
    await u.click(screen.getByRole("button", { name: "篩選" }));
    await waitFor(() =>
      expect(api.calls.filter((c) => c.key === "GET /api/v1/deployments").at(-1)!.url.searchParams.get("environment")).toBe("test"),
    );
    await u.click(screen.getByRole("button", { name: "清除" }));
    await waitFor(() =>
      expect(api.calls.filter((c) => c.key === "GET /api/v1/deployments").at(-1)!.url.searchParams.has("environment")).toBe(false),
    );
    expect(screen.getByLabelText("環境")).toHaveValue("");
  });

  it("分頁：下一頁帶 page=2", async () => {
    const api = mockApi({ ...routes(), "GET /api/v1/deployments": () => ok(rows, page(45)) });
    const u = userEvent.setup();
    render(<DeploymentsCenter />);
    await screen.findByRole("table", { name: "部署列表" });
    await u.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() =>
      expect(api.calls.filter((c) => c.key === "GET /api/v1/deployments").at(-1)!.url.searchParams.get("page")).toBe("2"),
    );
  });

  it("點「查看」載入既有的部署明細（GET /deployments/{id}）：計畫與日誌；可關閉", async () => {
    const api = mockApi({ ...routes(), "GET /api/v1/deployments/d-2": () => ok(detail) });
    const u = userEvent.setup();
    render(<DeploymentsCenter />);
    const table = await screen.findByRole("table", { name: "部署列表" });
    const body = within(table).getAllByRole("row").slice(1);
    await u.click(within(body[1]!).getByRole("button", { name: /查看部署/ }));

    const panel = await screen.findByRole("region", { name: "部署明細" });
    expect(await within(panel).findByText("健康檢查逾時")).toBeInTheDocument();
    expect(within(panel).getByRole("table", { name: "部署日誌" })).toBeInTheDocument();
    expect(within(panel).getByText("error")).toHaveAttribute("data-tone", "bad");
    expect(panel).toHaveTextContent("操作數：1");
    expect(api.calls.some((c) => c.key === "GET /api/v1/deployments/d-2")).toBe(true);

    await u.click(within(panel).getByRole("button", { name: "關閉" }));
    expect(screen.queryByRole("region", { name: "部署明細" })).not.toBeInTheDocument();
  });

  it("沒有部署：空狀態；篩選後沒有結果：另一種空狀態", async () => {
    mockApi({ ...routes(), "GET /api/v1/deployments": () => ok([], page(0)) });
    const u = userEvent.setup();
    render(<DeploymentsCenter />);
    expect(await screen.findByText("還沒有部署紀錄")).toBeInTheDocument();
    await u.selectOptions(screen.getByLabelText("狀態"), "failed");
    await u.click(screen.getByRole("button", { name: "篩選" }));
    expect(await screen.findByText("沒有符合條件的部署")).toBeInTheDocument();
  });

  it("沒有權限（403）：顯示錯誤說明與重試", async () => {
    mockApi({ ...routes(), "GET /api/v1/deployments": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限") });
    render(<DeploymentsCenter />);
    expect(await screen.findByText("無法載入部署列表")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重試" })).toBeInTheDocument();
  });
});
