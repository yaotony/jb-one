import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ReleaseDetailPage from "@/app/applications/releases/[id]/page";
import { makeDeployment } from "@/test/application-fixtures";
import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeReleaseDetail } from "@/test/release-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/applications/releases/r-1" }));

const GET = "GET /api/v1/releases/r-1";

async function renderDetail() {
  render(await ReleaseDetailPage({ params: Promise.resolve({ id: "r-1" }) }));
  await screen.findByRole("heading", { level: 2, name: "摘要" });
}

describe("申請明細 /applications/releases/[id]", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("摘要、閘門快照、版本比較連結", async () => {
    mockApi({ [GET]: () => ok(makeReleaseDetail({ can_approve: false })) });
    await renderDetail();
    const summary = screen.getByRole("region", { name: "摘要" });
    expect(summary).toHaveTextContent("IT 需求單");
    expect(summary).toHaveTextContent("v1 → v2");
    expect(summary).toHaveTextContent("請假單新增欄位");
    expect(within(summary).getByRole("link", { name: "比較版本" })).toHaveAttribute(
      "href",
      "/applications/a-1?tab=versions&from=v-1&to=v-2",
    );
    const snapshot = screen.getByRole("region", { name: "申請時的閘門快照" });
    expect(snapshot).toHaveTextContent("快照：QA 通過");
    expect(screen.queryByRole("region", { name: "處理這個申請" })).not.toBeInTheDocument();
  });

  it("核准紀錄：自動通過標示與意見；核准鏈顯示階段", async () => {
    mockApi({
      [GET]: () =>
        ok(
          makeReleaseDetail({
            can_approve: false,
            status: "owner_approved",
            current_stage: "it_admin",
            approvals: [
              {
                id: "ap-1",
                stage: "owner",
                approver: { id: "u-1", employee_no: "E001", username: "alice" },
                decision: "approved",
                comment: null,
                auto: true,
                created_at: "2026-12-26T03:00:00Z",
              },
              {
                id: "ap-2",
                stage: "it_admin",
                approver: { id: "u-9", employee_no: "E009", username: "root" },
                decision: "rejected",
                comment: "欄位命名不合規",
                auto: false,
                created_at: "2026-12-26T04:00:00Z",
              },
            ],
          }),
        ),
    });
    await renderDetail();
    const list = screen.getByRole("list", { name: "核准紀錄" });
    const [auto, rejected] = within(list).getAllByRole("listitem");
    expect(within(auto!).getByText("自動通過")).toBeInTheDocument();
    expect(rejected).toHaveTextContent("退回");
    expect(rejected).toHaveTextContent("意見：欄位命名不合規");
    expect(screen.getByRole("list", { name: "核准流程" })).toBeInTheDocument();
  });

  it("部署結果與錯誤：顯示 error_code 與 error_message", async () => {
    mockApi({
      [GET]: () =>
        ok(
          makeReleaseDetail({
            can_approve: false,
            status: "failed",
            current_stage: null,
            error_code: "HEALTHCHECK_FAILED",
            error_message: "服務起不來，已自動回復",
            deployment: makeDeployment({ environment: "production", status: "failed", version: 2 }),
          }),
        ),
    });
    await renderDetail();
    const deploy = screen.getByRole("region", { name: "部署結果" });
    expect(deploy).toHaveTextContent("部署失敗");
    expect(deploy).toHaveTextContent("HEALTHCHECK_FAILED");
    expect(deploy).toHaveTextContent("服務起不來，已自動回復");
  });

  it("核准：意見選填，POST approve 並更新畫面", async () => {
    const api = mockApi({
      [GET]: () => ok(makeReleaseDetail()),
      "POST /api/v1/releases/r-1/approve": () =>
        ok(makeReleaseDetail({ status: "owner_approved", current_stage: "it_admin", can_approve: false })),
    });
    const u = userEvent.setup();
    await renderDetail();
    await u.type(screen.getByLabelText("意見（核准選填，退回必填）"), "可以");
    await u.click(screen.getByRole("button", { name: "核准" }));
    await screen.findByText("等 IT Admin 核准");
    expect(JSON.parse(api.calls.find((c) => c.method === "POST")!.body!)).toEqual({ comment: "可以" });
    expect(screen.queryByRole("button", { name: "核准" })).not.toBeInTheDocument();
  });

  it("核准不填意見：body 是空物件", async () => {
    const api = mockApi({
      [GET]: () => ok(makeReleaseDetail()),
      "POST /api/v1/releases/r-1/approve": () => ok(makeReleaseDetail({ can_approve: false })),
    });
    await renderDetail();
    await userEvent.setup().click(screen.getByRole("button", { name: "核准" }));
    await waitFor(() => expect(api.calls.some((c) => c.method === "POST")).toBe(true));
    expect(JSON.parse(api.calls.find((c) => c.method === "POST")!.body!)).toEqual({});
  });

  it("退回：意見空白時不能送出；填了才 POST reject", async () => {
    const api = mockApi({
      [GET]: () => ok(makeReleaseDetail()),
      "POST /api/v1/releases/r-1/reject": () =>
        ok(makeReleaseDetail({ status: "rejected", current_stage: null, can_approve: false })),
    });
    const u = userEvent.setup();
    await renderDetail();
    const reject = screen.getByRole("button", { name: "退回" });
    expect(reject).toBeDisabled();
    await u.type(screen.getByLabelText("意見（核准選填，退回必填）"), "   ");
    expect(reject).toBeDisabled();
    await u.type(screen.getByLabelText("意見（核准選填，退回必填）"), "欄位要改名");
    expect(reject).toBeEnabled();
    await u.click(reject);
    await screen.findByText("已退回");
    expect(JSON.parse(api.calls.find((c) => c.method === "POST")!.body!)).toEqual({ comment: "欄位要改名" });
  });

  it("取消申請：先確認，確認後 POST cancel", async () => {
    const api = mockApi({
      [GET]: () => ok(makeReleaseDetail({ can_approve: false, can_cancel: true })),
      "POST /api/v1/releases/r-1/cancel": () =>
        ok(makeReleaseDetail({ status: "cancelled", current_stage: null, can_approve: false, can_cancel: false })),
    });
    const u = userEvent.setup();
    await renderDetail();
    await u.click(screen.getByRole("button", { name: "取消申請" }));
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
    const confirm = screen.getByRole("group", { name: "確認取消申請" });
    await u.click(within(confirm).getByRole("button", { name: "先不要" }));
    expect(screen.queryByRole("group", { name: "確認取消申請" })).not.toBeInTheDocument();
    await u.click(screen.getByRole("button", { name: "取消申請" }));
    await u.click(within(screen.getByRole("group", { name: "確認取消申請" })).getByRole("button", { name: "確認取消" }));
    await screen.findByText("已取消");
    expect(api.calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("操作失敗：顯示錯誤訊息", async () => {
    mockApi({
      [GET]: () => ok(makeReleaseDetail()),
      "POST /api/v1/releases/r-1/approve": () => fail(409, "RELEASE_STATE_CONFLICT", "申請已被處理"),
    });
    await renderDetail();
    await userEvent.setup().click(screen.getByRole("button", { name: "核准" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("申請已被處理");
  });

  it("404：找不到或沒有權限", async () => {
    mockApi({ [GET]: () => fail(404, "NOT_FOUND", "找不到") });
    render(await ReleaseDetailPage({ params: Promise.resolve({ id: "r-1" }) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個申請，或你沒有權限查看");
  });
});
