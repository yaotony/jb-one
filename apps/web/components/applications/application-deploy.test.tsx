import type { DeploymentDetail } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeApplication, makeDeployment, makeVersion } from "@/test/application-fixtures";

import { ApplicationDeployments } from "./application-deployments";
import { ApplicationDetail } from "./application-detail";
import { ApplicationVersions } from "./application-versions";

vi.mock("next/navigation", () => ({ usePathname: () => "/applications/a-1" }));

const page = (total: number) => ({ page: 1, page_size: 20, total });

function makeDetail(over: Partial<DeploymentDetail> = {}): DeploymentDetail {
  return {
    ...makeDeployment({ id: "dep-new", app_version_id: "v-3", version: 3, status: "queued" }),
    application_id: "a-1",
    plan: {},
    log: [],
    ...over,
  };
}

/** v3 最新、v2 是目前測試版本、v1 較舊、v4 已退回。 */
const versions = [
  makeVersion({ id: "v-4", version: 4, status: "rejected" }),
  makeVersion({ id: "v-3", version: 3, status: "validated" }),
  makeVersion({ id: "v-2", version: 2, status: "deployed" }),
  makeVersion({ id: "v-1", version: 1, status: "superseded" }),
];

function versionRoutes() {
  return { "GET /api/v1/applications/a-1/versions": () => ok(versions, page(4)) };
}

async function renderVersions(over: Parameters<typeof makeApplication>[0] = {}, onDeployed = vi.fn()) {
  render(<ApplicationVersions application={makeApplication(over)} onDeployed={onDeployed} pollIntervalMs={10} />);
  const table = await screen.findByRole("table", { name: "版本列表" });
  const row = (version: number) =>
    within(table)
      .getAllByRole("row")
      .find((r) => within(r).queryByText(`v${version}`) !== null)!;
  return { row, onDeployed };
}

describe("版本分頁的部署操作", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("can_manage=false：沒有任何部署按鈕", async () => {
    mockApi(versionRoutes());
    await renderVersions({ can_manage: false });
    expect(screen.queryByRole("button", { name: /部署到測試環境|回復到這一版/ })).not.toBeInTheDocument();
  });

  it("三種狀況：目前測試版本無按鈕、較舊版本切回、較新版本部署；rejected 無按鈕", async () => {
    mockApi(versionRoutes());
    const { row } = await renderVersions();

    expect(within(row(2)).getByText("目前測試版本")).toBeInTheDocument();
    expect(within(row(2)).queryByRole("button", { name: /部署到測試環境|回復到這一版/ })).not.toBeInTheDocument();

    expect(within(row(1)).getByRole("button", { name: /回復到這一版/ })).toBeInTheDocument();
    expect(within(row(3)).getByRole("button", { name: /部署到測試環境/ })).toBeInTheDocument();
    expect(within(row(4)).queryByRole("button", { name: /部署到測試環境|回復到這一版/ })).not.toBeInTheDocument();
  });

  it("沒有測試版本時所有（非 rejected）版本都是「部署到測試環境」", async () => {
    mockApi(versionRoutes());
    const { row } = await renderVersions({ test_version_id: null, test_version: null, status: "draft" });
    expect(within(row(1)).getByRole("button", { name: /部署到測試環境/ })).toBeInTheDocument();
    expect(screen.queryByText("目前測試版本")).not.toBeInTheDocument();
  });

  it("按下部署先出現頁內確認列，取消不送出", async () => {
    const api = mockApi(versionRoutes());
    const u = userEvent.setup();
    const { row } = await renderVersions();

    await u.click(within(row(3)).getByRole("button", { name: /部署到測試環境/ }));
    const confirm = screen.getByRole("group", { name: "確認部署" });
    expect(confirm).toHaveTextContent("確定把 v3 部署到測試環境？");

    await u.click(within(confirm).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("group", { name: "確認部署" })).not.toBeInTheDocument();
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("切回舊版的確認文案說明資料不會變動", async () => {
    mockApi(versionRoutes());
    const u = userEvent.setup();
    const { row } = await renderVersions();
    await u.click(within(row(1)).getByRole("button", { name: /回復到這一版/ }));
    expect(screen.getByRole("group", { name: "確認部署" })).toHaveTextContent(
      "確定把測試環境切回 v1？資料不會變動。",
    );
  });

  it("確認後 POST 正確 body，輪詢 queued → running → succeeded 並呼叫 onDeployed", async () => {
    const statuses: DeploymentDetail["status"][] = ["queued", "running", "succeeded"];
    let polls = 0;
    const api = mockApi({
      ...versionRoutes(),
      "POST /api/v1/applications/a-1/deployments": () =>
        ok(makeDeployment({ id: "dep-new", app_version_id: "v-3", version: 3, status: "queued" }), {}, 202),
      "GET /api/v1/deployments/dep-new": () => ok(makeDetail({ status: statuses[Math.min(polls++, 2)]! })),
    });
    const u = userEvent.setup();
    const { row, onDeployed } = await renderVersions();

    await u.click(within(row(3)).getByRole("button", { name: /部署到測試環境/ }));
    await u.click(screen.getByRole("button", { name: "確認" }));

    const post = api.calls.find((c) => c.method === "POST")!;
    expect(JSON.parse(post.body!)).toEqual({ app_version_id: "v-3", environment: "test" });

    // 進行中：所有部署按鈕停用
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/排入佇列|正在/));
    for (const button of screen.getAllByRole("button", { name: /部署到測試環境|回復到這一版/ })) {
      expect(button).toBeDisabled();
    }

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("v3 已部署到測試環境"));
    expect(polls).toBe(3);
    expect(onDeployed).toHaveBeenCalledTimes(1);
  });

  it("部署失敗：列出破壞性變更的欄位、說明與建議", async () => {
    mockApi({
      ...versionRoutes(),
      "POST /api/v1/applications/a-1/deployments": () => ok(makeDeployment({ id: "dep-new", status: "queued" }), {}, 202),
      "GET /api/v1/deployments/dep-new": () =>
        ok(
          makeDetail({
            status: "failed",
            plan: {
              status: "rejected",
              destructive: [
                {
                  entity: "work_request",
                  field: "title",
                  code: "type_changed",
                  message: "欄位 work_request.title 的型別從 string 改成 integer",
                  suggestion: "改用新的欄位代碼，或在應用程式中心「重設測試資料」後再部署",
                },
              ],
            },
          }),
        ),
    });
    const u = userEvent.setup();
    const { row, onDeployed } = await renderVersions();
    await u.click(within(row(3)).getByRole("button", { name: /部署到測試環境/ }));
    await u.click(screen.getByRole("button", { name: "確認" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("v3 部署失敗");
    const item = within(alert).getByRole("listitem");
    expect(item).toHaveTextContent("work_request.title");
    expect(item).toHaveTextContent("欄位 work_request.title 的型別從 string 改成 integer");
    expect(item).toHaveTextContent("建議：改用新的欄位代碼，或在應用程式中心「重設測試資料」後再部署");
    expect(onDeployed).not.toHaveBeenCalled();
  });

  it("部署失敗且沒有破壞性變更：顯示紀錄最後一筆 error 訊息", async () => {
    mockApi({
      ...versionRoutes(),
      "POST /api/v1/applications/a-1/deployments": () => ok(makeDeployment({ id: "dep-new", status: "queued" }), {}, 202),
      "GET /api/v1/deployments/dep-new": () =>
        ok(
          makeDetail({
            status: "failed",
            log: [
              { at: "2026-12-21T03:00:00Z", level: "info", event: "started", message: "開始部署" },
              { at: "2026-12-21T03:00:01Z", level: "error", event: "failed", message: "runtime 無法連線" },
            ],
          }),
        ),
    });
    const u = userEvent.setup();
    const { row } = await renderVersions();
    await u.click(within(row(3)).getByRole("button", { name: /部署到測試環境/ }));
    await u.click(screen.getByRole("button", { name: "確認" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("runtime 無法連線");
  });

  it("缺應用憑證：部署停在等待憑證，顯示缺少的名稱並停止輪詢", async () => {
    const api = mockApi({
      ...versionRoutes(),
      "POST /api/v1/applications/a-1/deployments": () => ok(makeDeployment({ id: "dep-new", status: "queued" }), {}, 202),
      "GET /api/v1/deployments/dep-new": () =>
        ok(
          makeDetail({
            status: "waiting_secrets",
            log: [
              { at: "2026-12-26T03:00:00Z", level: "info", event: "queued", message: "已排入部署佇列" },
              {
                at: "2026-12-26T03:00:01Z",
                level: "warning",
                event: "waiting_secrets",
                message: "等待應用憑證：HR_API_KEY；IT Admin 在應用的「憑證設定」填入後會自動重新部署",
              },
            ],
          }),
        ),
    });
    const u = userEvent.setup();
    const { row, onDeployed } = await renderVersions();
    await u.click(within(row(3)).getByRole("button", { name: /部署到測試環境/ }));
    await u.click(screen.getByRole("button", { name: "確認" }));
    const status = await screen.findByText(/v3 等待應用憑證/);
    expect(status).toHaveTextContent("HR_API_KEY");
    const polls = () => api.calls.filter((call) => call.key === "GET /api/v1/deployments/dep-new").length;
    const before = polls();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(polls()).toBe(before);
    expect(onDeployed).not.toHaveBeenCalled();
  });

  it("409 DEPLOYMENT_IN_PROGRESS：顯示後端訊息，不輪詢", async () => {
    const api = mockApi({
      ...versionRoutes(),
      "POST /api/v1/applications/a-1/deployments": () =>
        fail(409, "DEPLOYMENT_IN_PROGRESS", "這個應用有部署正在進行，請等它完成"),
    });
    const u = userEvent.setup();
    const { row } = await renderVersions();
    await u.click(within(row(3)).getByRole("button", { name: /部署到測試環境/ }));
    await u.click(screen.getByRole("button", { name: "確認" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("這個應用有部署正在進行，請等它完成");
    expect(api.calls.some((c) => c.key.startsWith("GET /api/v1/deployments/"))).toBe(false);
  });
});

describe("部署紀錄分頁", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("「類型」欄：有 rollback_from 顯示切回，否則顯示部署", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/deployments": () =>
        ok([makeDeployment({ id: "d-2", rollback_from: "v-3" }), makeDeployment({ id: "d-1" })], page(2)),
    });
    render(<ApplicationDeployments applicationId="a-1" pollIntervalMs={10} />);
    const table = await screen.findByRole("table", { name: "部署紀錄" });
    expect(within(table).getByRole("columnheader", { name: "類型" })).toBeInTheDocument();
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByText("切回")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("部署")).toBeInTheDocument();
  });

  it("「環境」欄顯示測試／正式，「來源」欄顯示觸發來源，回復原因顯示在類型欄", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/deployments": () =>
        ok(
          [
            makeDeployment({
              id: "d-3",
              environment: "production",
              triggered_by: "auto_rollback",
              rollback_from: "v-3",
              rollback_reason: "健康檢查失敗",
            }),
            makeDeployment({ id: "d-2", environment: "production", triggered_by: "release" }),
            makeDeployment({ id: "d-1", environment: "test", triggered_by: "agent" }),
          ],
          page(3),
        ),
    });
    render(<ApplicationDeployments applicationId="a-1" pollIntervalMs={10} />);
    const table = await screen.findByRole("table", { name: "部署紀錄" });
    expect(within(table).getByRole("columnheader", { name: "來源" })).toBeInTheDocument();
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("正式");
    expect(rows[0]).toHaveTextContent("自動回復");
    expect(rows[0]).toHaveTextContent("原因：健康檢查失敗");
    expect(rows[1]).toHaveTextContent("正式");
    expect(rows[1]).toHaveTextContent("發布核准");
    expect(rows[2]).toHaveTextContent("測試");
    expect(rows[2]).toHaveTextContent("AI 任務");
    expect(rows[2]).not.toHaveTextContent("原因");
  });

  it("有排隊中的列時自動重新載入，直到都結束", async () => {
    let calls = 0;
    mockApi({
      "GET /api/v1/applications/a-1/deployments": () => {
        calls += 1;
        return ok([makeDeployment({ status: calls < 3 ? "running" : "succeeded" })], page(1));
      },
    });
    render(<ApplicationDeployments applicationId="a-1" pollIntervalMs={10} />);
    expect(await screen.findByText("已部署")).toBeInTheDocument();
    const settled = calls;
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(calls).toBe(settled);
    expect(settled).toBeGreaterThanOrEqual(3);
  });
});

describe("應用明細頂部：開啟測試環境與重設測試資料", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  const detailRoutes = (over: Parameters<typeof makeApplication>[0] = {}) => ({
    "GET /api/v1/applications/a-1": () => ok(makeApplication(over)),
  });

  it("「開啟測試環境」連到 /apps/{code}/test，只在有測試版本時出現", async () => {
    mockApi(detailRoutes());
    const { unmount } = render(<ApplicationDetail applicationId="a-1" />);
    expect(await screen.findByRole("link", { name: "開啟測試環境" })).toHaveAttribute("href", "/apps/it_request/test");
    expect(screen.queryByRole("link", { name: "開啟正式環境" })).not.toBeInTheDocument();
    unmount();

    mockApi(detailRoutes({ test_version_id: null, test_version: null, status: "draft" }));
    render(<ApplicationDetail applicationId="a-1" />);
    await screen.findByRole("heading", { level: 1, name: "IT 需求單" });
    expect(screen.queryByRole("link", { name: "開啟測試環境" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重設測試資料" })).not.toBeInTheDocument();
  });

  it("已發布：多一個「開啟正式環境」連到 /apps/{code}", async () => {
    mockApi(detailRoutes({ status: "published", current_version_id: "v-2", current_version: 2 }));
    render(<ApplicationDetail applicationId="a-1" />);
    expect(await screen.findByRole("link", { name: "開啟正式環境" })).toHaveAttribute("href", "/apps/it_request");
    expect(screen.getByRole("link", { name: "開啟測試環境" })).toHaveAttribute("href", "/apps/it_request/test");
  });

  it("can_manage=false：沒有重設測試資料按鈕，但仍可開啟測試環境", async () => {
    mockApi(detailRoutes({ can_manage: false }));
    render(<ApplicationDetail applicationId="a-1" />);
    expect(await screen.findByRole("link", { name: "開啟測試環境" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重設測試資料" })).not.toBeInTheDocument();
  });

  it("重設測試資料：輸入正確應用代碼才能確認，成功顯示「已清空 N 筆資料」", async () => {
    const api = mockApi({
      ...detailRoutes(),
      "POST /api/v1/applications/a-1/test-data/reset": () =>
        ok({ tables: [{ name: "work_request", rows_deleted: 7 }], rows_deleted_total: 7, reset_at: "2026-12-26T03:00:00Z" }),
    });
    const u = userEvent.setup();
    render(<ApplicationDetail applicationId="a-1" />);
    await u.click(await screen.findByRole("button", { name: "重設測試資料" }));

    const panel = screen.getByRole("group", { name: "重設測試資料" });
    const confirm = within(panel).getByRole("button", { name: "確認重設" });
    expect(confirm).toBeDisabled();
    await u.type(within(panel).getByLabelText("應用代碼"), "wrong");
    expect(confirm).toBeDisabled();

    await u.clear(within(panel).getByLabelText("應用代碼"));
    await u.type(within(panel).getByLabelText("應用代碼"), "it_request");
    expect(confirm).toBeEnabled();
    await u.click(confirm);

    expect(await within(panel).findByRole("status")).toHaveTextContent("已清空 7 筆資料");
    const post = api.calls.find((c) => c.method === "POST")!;
    expect(JSON.parse(post.body!)).toEqual({ confirm_code: "it_request" });
  });

  it("重設失敗：顯示後端訊息", async () => {
    mockApi({
      ...detailRoutes(),
      "POST /api/v1/applications/a-1/test-data/reset": () =>
        fail(503, "RUNTIME_UNAVAILABLE", "應用執行服務暫時無法使用"),
    });
    const u = userEvent.setup();
    render(<ApplicationDetail applicationId="a-1" />);
    await u.click(await screen.findByRole("button", { name: "重設測試資料" }));
    await u.type(screen.getByLabelText("應用代碼"), "it_request");
    await u.click(screen.getByRole("button", { name: "確認重設" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("應用執行服務暫時無法使用");
  });

  it("部署成功後重新載入應用（測試版本更新）", async () => {
    let appCalls = 0;
    mockApi({
      "GET /api/v1/applications/a-1": () => {
        appCalls += 1;
        return ok(appCalls === 1 ? makeApplication() : makeApplication({ test_version_id: "v-3", test_version: 3 }));
      },
      ...versionRoutes(),
      "POST /api/v1/applications/a-1/deployments": () => ok(makeDeployment({ id: "dep-new", status: "queued" }), {}, 202),
      "GET /api/v1/deployments/dep-new": () => ok(makeDetail({ status: "succeeded" })),
    });
    const u = userEvent.setup();
    render(<ApplicationDetail applicationId="a-1" pollIntervalMs={10} />);
    await u.click(await screen.findByRole("tab", { name: "版本" }));
    const table = await screen.findByRole("table", { name: "版本列表" });
    const row3 = within(table).getAllByRole("row").find((r) => within(r).queryByText("v3") !== null)!;
    await u.click(within(row3).getByRole("button", { name: /部署到測試環境/ }));
    await u.click(screen.getByRole("button", { name: "確認" }));

    await waitFor(() => expect(appCalls).toBe(2));
    await waitFor(() => expect(within(screen.getByRole("table", { name: "版本列表" })).getByText("目前測試版本")).toBeInTheDocument());
    const row3After = within(screen.getByRole("table", { name: "版本列表" }))
      .getAllByRole("row")
      .find((r) => within(r).queryByText("v3") !== null)!;
    expect(within(row3After).getByText("目前測試版本")).toBeInTheDocument();
  });
});
