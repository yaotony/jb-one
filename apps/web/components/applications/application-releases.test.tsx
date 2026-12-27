import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeApplication } from "@/test/application-fixtures";
import { makeRelease, makeRollbackPreview, prodDeployment, schemaCheck } from "@/test/release-fixtures";

import { ApplicationReleases, rollbackCandidates } from "./application-releases";

vi.mock("next/navigation", () => ({ usePathname: () => "/applications/a-1" }));

const RELEASES = "GET /api/v1/applications/a-1/releases";
const DEPLOYMENTS = "GET /api/v1/applications/a-1/deployments";
const PREVIEW = "GET /api/v1/applications/a-1/environments/production/rollback-preview";
const ROLLBACK = "POST /api/v1/applications/a-1/environments/production/rollback";
const page = (total: number) => ({ page: 1, page_size: 20, total });

/** 正式環境：v3 是目前版本；v2 與 v1 曾成功部署；v4 部署失敗；另有一筆測試環境部署。 */
const deployments = [
  prodDeployment({ id: "d-4", app_version_id: "v-4", version: 4, status: "failed" }),
  prodDeployment({ id: "d-3", app_version_id: "v-3", version: 3 }),
  prodDeployment({ id: "d-2", app_version_id: "v-2", version: 2, rollback_from: "v-3", rollback_reason: "出包" }),
  prodDeployment({ id: "d-1", app_version_id: "v-1", version: 1 }),
  { ...prodDeployment({ id: "d-t", app_version_id: "v-9", version: 9 }), environment: "test" as const },
];

const baseRoutes = () => ({
  [RELEASES]: () => ok([makeRelease({ id: "r-5", status: "deployed", current_stage: null })], page(1)),
  [DEPLOYMENTS]: () => ok(deployments, page(deployments.length)),
});

const app = (over: Parameters<typeof makeApplication>[0] = {}) =>
  makeApplication({ status: "published", current_version_id: "v-3", current_version: 3, ...over });

describe("rollbackCandidates", () => {
  it("只列正式環境成功過、且不是目前版本的版本，新到舊", () => {
    expect(rollbackCandidates(deployments.filter((d) => d.environment === "production"), "v-3")).toEqual([
      { id: "v-2", version: 2 },
      { id: "v-1", version: 1 },
    ]);
  });
});

describe("ApplicationReleases（發布分頁）", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("列出發布申請與正式環境的部署紀錄（測試環境的不列）", async () => {
    const { calls } = mockApi(baseRoutes());
    render(<ApplicationReleases application={app()} />);
    const releases = await screen.findByRole("table", { name: "發布申請" });
    expect(within(releases).getByRole("link", { name: "查看申請" })).toHaveAttribute("href", "/applications/releases/r-5");
    expect(releases).toHaveTextContent("v1 → v2");
    const prod = await screen.findByRole("table", { name: "正式環境部署紀錄" });
    const rows = within(prod).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(4);
    expect(prod).toHaveTextContent("原因：出包");
    expect(prod).not.toHaveTextContent("v9");
    // 部署紀錄由後端篩選正式環境、一次取 100 筆
    const query = calls.find((call) => call.key === DEPLOYMENTS)?.url.searchParams;
    expect(query?.get("environment")).toBe("production");
    expect(query?.get("page_size")).toBe("100");
  });

  it("沒有資料：空狀態", async () => {
    mockApi({ [RELEASES]: () => ok([], page(0)), [DEPLOYMENTS]: () => ok([], page(0)) });
    render(<ApplicationReleases application={app()} />);
    expect(await screen.findByText("還沒有發布申請")).toBeInTheDocument();
    expect(await screen.findByText("還沒有正式環境的部署紀錄")).toBeInTheDocument();
  });

  it("不是 can_manage：沒有回復按鈕", async () => {
    mockApi(baseRoutes());
    render(<ApplicationReleases application={app({ can_manage: false })} />);
    await screen.findByRole("table", { name: "正式環境部署紀錄" });
    expect(screen.queryByRole("button", { name: /回復到這個版本/ })).not.toBeInTheDocument();
  });

  it("can_manage：只對 v2、v1 提供回復（目前版本 v3 與失敗的 v4 不提供）", async () => {
    mockApi(baseRoutes());
    render(<ApplicationReleases application={app()} />);
    const list = await screen.findByRole("list", { name: "可回復的版本" });
    expect(within(list).getAllByRole("button").map((b) => b.getAttribute("aria-label"))).toEqual([
      "回復到這個版本 v2",
      "回復到這個版本 v1",
    ]);
  });

  it("回復：先 GET rollback-preview（顯示 retained），原因必填，POST 帶 to_version_id 與 reason，之後重新載入列表", async () => {
    const api = mockApi({
      ...baseRoutes(),
      [PREVIEW]: () => ok(makeRollbackPreview({ to_version: { id: "v-2", version: 2 } })),
      [ROLLBACK]: () => ok(prodDeployment({ status: "queued" }), {}, 202),
    });
    const onRolledBack = vi.fn();
    const u = userEvent.setup();
    render(<ApplicationReleases application={app()} onRolledBack={onRolledBack} />);
    await u.click(await screen.findByRole("button", { name: "回復到這個版本 v2" }));
    const dialog = await screen.findByRole("dialog", { name: "回復正式環境到 v2" });
    expect(api.calls.find((c) => c.key === PREVIEW)!.url.searchParams.get("to")).toBe("v-2");
    expect(await within(dialog).findByRole("list", { name: "會保留的欄位" })).toHaveTextContent("新欄位保留不刪");

    const confirm = within(dialog).getByRole("button", { name: "確認回復" });
    expect(confirm).toBeDisabled();
    await u.type(within(dialog).getByLabelText("回復原因（必填）"), "   ");
    expect(confirm).toBeDisabled();
    await u.type(within(dialog).getByLabelText("回復原因（必填）"), "新版有 bug");
    expect(confirm).toBeEnabled();

    const deploymentCalls = () => api.calls.filter((c) => c.key === DEPLOYMENTS).length;
    const before = deploymentCalls();
    await u.click(confirm);
    expect(await within(dialog).findByRole("status")).toHaveTextContent("已排入回復");
    expect(JSON.parse(api.calls.find((c) => c.key === ROLLBACK)!.body!)).toEqual({
      to_version_id: "v-2",
      reason: "新版有 bug",
    });
    await waitFor(() => expect(deploymentCalls()).toBe(before + 1));
    expect(onRolledBack).toHaveBeenCalled();
  });

  it("回復預覽 blocked：說明不能回復，確認按鈕 disabled（即使填了原因）", async () => {
    const api = mockApi({
      ...baseRoutes(),
      [PREVIEW]: () =>
        ok(
          makeRollbackPreview({
            blocked: true,
            schema_check: schemaCheck({
              status: "rejected",
              is_rollback: true,
              blocked: [{ entity: "leave", field: "days", code: "X", message: "資料會遺失", suggestion: "先匯出資料" }],
            }),
          }),
        ),
    });
    const u = userEvent.setup();
    render(<ApplicationReleases application={app()} />);
    await u.click(await screen.findByRole("button", { name: "回復到這個版本 v2" }));
    const dialog = await screen.findByRole("dialog", { name: /回復正式環境到 v2/ });
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("不能回復到這個版本");
    expect(within(dialog).getByText("建議：先匯出資料")).toBeInTheDocument();
    await u.type(within(dialog).getByLabelText("回復原因（必填）"), "要回復");
    expect(within(dialog).getByRole("button", { name: "確認回復" })).toBeDisabled();
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("回復失敗：顯示錯誤訊息，不顯示已排入", async () => {
    mockApi({
      ...baseRoutes(),
      [PREVIEW]: () => ok(makeRollbackPreview()),
      [ROLLBACK]: () => fail(409, "ROLLBACK_BLOCKED", "目前有部署進行中"),
    });
    const u = userEvent.setup();
    render(<ApplicationReleases application={app()} />);
    await u.click(await screen.findByRole("button", { name: "回復到這個版本 v1" }));
    const dialog = await screen.findByRole("dialog", { name: /回復正式環境到 v1/ });
    await u.type(await within(dialog).findByLabelText("回復原因（必填）"), "x");
    await u.click(within(dialog).getByRole("button", { name: "確認回復" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("目前有部署進行中");
    expect(within(dialog).queryByRole("status")).not.toBeInTheDocument();
  });
});
