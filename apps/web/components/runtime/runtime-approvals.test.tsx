import type { Dsl, RuntimeApprovalView, RuntimeRecord } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import {
  approvalChainView,
  emptyApprovals,
  historyFixture,
  makeRecord,
  manifest,
  ok,
  requestsTo,
  routedFetch,
  RT,
  stateRef,
} from "@/test/runtime-fixtures";

import { RuntimeDetailPage } from "./runtime-detail";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));

const ONE = `${RT}/entities/work_request/records/r-1`;
const detailPage = manifest.pages[2] as Dsl.DetailPage;

const submitView: RuntimeApprovalView = {
  ...emptyApprovals,
  transitions: [
    {
      code: "submit",
      name: "送出需求",
      to: stateRef("pending_manager", "待主管核准"),
      require_comment: false,
      has_approval: true,
      fields: [{ field: "estimated_hours", name: "預估工時", required: true }],
    },
    {
      code: "withdraw",
      name: "撤回",
      to: stateRef("draft", "草稿"),
      require_comment: true,
      has_approval: false,
      fields: [],
    },
  ],
};

const decideView: RuntimeApprovalView = { ...approvalChainView, approval_actions: ["approve", "reject"] };

function renderDetail(routes: Record<string, () => Response> = {}, view: RuntimeApprovalView = emptyApprovals, record?: RuntimeRecord) {
  const fetchImpl = routedFetch({
    [`GET ${ONE}`]: () => ok(record ?? makeRecord()),
    [`GET ${ONE}/history`]: () => ok(historyFixture),
    [`GET ${ONE}/approvals`]: () => ok(view),
    ...routes,
  });
  render(
    <RuntimeDetailPage code="it_request" manifest={manifest} page={detailPage} recordId="r-1" clientOptions={clientOptions(fetchImpl)} />,
  );
  return fetchImpl;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("簽核鏈", () => {
  it("由新到舊顯示每張簽核單，含被退回的；每關、每位核准人都有狀態", async () => {
    renderDetail({}, approvalChainView);
    const chain = await screen.findByRole("region", { name: "簽核鏈" });
    expect(within(chain).getByTestId("approval-state")).toHaveTextContent("待資訊中心審核");

    const articles = within(chain).getAllByRole("article");
    expect(articles.map((article) => article.getAttribute("data-status"))).toEqual(["in_progress", "rejected"]);
    expect(articles[0]).toHaveTextContent("簽核中");
    expect(articles[1]).toHaveTextContent("已退回");
    expect(articles[1]).toHaveTextContent("已退回到「草稿」");

    // 條件跳過標示
    const skipped = within(articles[0]!).getByTestId("step-director");
    expect(skipped).toHaveTextContent("條件不成立，已跳過");
    // 核准人：名字、意見、時間
    const manager = within(articles[0]!).getByTestId("step-manager");
    expect(manager).toHaveTextContent("陳主管");
    expect(manager).toHaveTextContent("已核准");
    expect(manager).toHaveTextContent("「同意」");
    expect(manager).toHaveTextContent("2026-12-26 10:00");
    // 停用的核准人
    const it = within(articles[0]!).getByTestId("step-it_center");
    expect(it).toHaveTextContent("林資訊");
    expect(it).toHaveTextContent("張離職");
    expect(it).toHaveTextContent("已停用");
    expect(it).toHaveTextContent("全部同意");
    // 被退回那張的意見
    expect(within(articles[1]!).getByTestId("step-manager")).toHaveTextContent("「工時估太少」");
    // 工單格子
    const order = within(articles[0]!).getByRole("list", { name: "簽核關卡" });
    expect(order.querySelectorAll("[data-stage]")).toHaveLength(3);
    expect([...order.querySelectorAll("[data-stage]")].map((cell) => cell.getAttribute("data-stage"))).toEqual([
      "done",
      "skipped",
      "doing",
    ]);
  });

  it("還沒有簽核單：說明尚未送出", async () => {
    renderDetail();
    expect(await screen.findByText("尚未送出簽核")).toBeInTheDocument();
    expect(screen.getByTestId("approval-state")).toHaveTextContent("草稿");
  });

  it("DSL 的 show_approvals 是 false：不顯示簽核鏈，但動作按鈕仍在", async () => {
    const fetchImpl = routedFetch({
      [`GET ${ONE}`]: () => ok(makeRecord()),
      [`GET ${ONE}/history`]: () => ok(historyFixture),
      [`GET ${ONE}/approvals`]: () => ok(submitView),
    });
    render(
      <RuntimeDetailPage
        code="it_request"
        manifest={manifest}
        page={{ ...detailPage, show_approvals: false }}
        recordId="r-1"
        clientOptions={clientOptions(fetchImpl)}
      />,
    );
    expect(await screen.findByRole("button", { name: "送出需求" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "簽核鏈" })).not.toBeInTheDocument();
  });

  it("簽核資料載入失敗：顯示錯誤，其他內容照常", async () => {
    renderDetail({ [`GET ${ONE}/approvals`]: () => jsonResponse(apiFail("FORBIDDEN", "沒有權限"), 403) });
    const chain = await screen.findByRole("region", { name: "簽核鏈" });
    expect(within(chain).getByRole("alert")).toHaveTextContent("沒有權限");
    expect(screen.getByRole("region", { name: "基本資料" })).toBeInTheDocument();
  });
});

describe("動作按鈕", () => {
  it("只渲染 transitions 與 approval_actions，沒有的就不出現", async () => {
    renderDetail({}, submitView);
    expect(await screen.findByRole("button", { name: "送出需求" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "撤回" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "核准" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "退回" })).not.toBeInTheDocument();
  });

  it("approval_actions 有 approve／reject：出現核准與退回", async () => {
    renderDetail({}, decideView);
    expect(await screen.findByRole("button", { name: "核准" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "退回" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "送出需求" })).not.toBeInTheDocument();
  });

  it("沒有可做的動作：沒有任何簽核按鈕", async () => {
    renderDetail({}, approvalChainView);
    await screen.findByRole("region", { name: "簽核鏈" });
    for (const name of ["核准", "退回", "送出需求", "撤回"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
  });

  it("只有 approve 時沒有退回按鈕", async () => {
    renderDetail({}, { ...decideView, approval_actions: ["approve"] });
    expect(await screen.findByRole("button", { name: "核准" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "退回" })).not.toBeInTheDocument();
  });
});

describe("意見與欄位對話框", () => {
  it("退回意見必填：空的不送出；填了才 POST，成功後重新載入記錄、簽核鏈與異動紀錄", async () => {
    let approvalsCalls = 0;
    const fetchImpl = renderDetail(
      {
        [`GET ${ONE}/approvals`]: () => {
          approvalsCalls += 1;
          return ok(decideView);
        },
        [`POST ${ONE}/approval/reject`]: () => ok({ record: makeRecord(), approvals: emptyApprovals }),
      },
      decideView,
    );
    await userEvent.click(await screen.findByRole("button", { name: "退回" }));
    const dialog = screen.getByRole("dialog", { name: "退回" });
    await userEvent.click(within(dialog).getByRole("button", { name: "確定退回" }));
    expect(within(dialog).getByText("退回時必須填寫意見")).toBeInTheDocument();
    expect(requestsTo(fetchImpl, "POST", "/approval/reject")).toHaveLength(0);

    await userEvent.type(within(dialog).getByLabelText(/意見/), "請補工時說明");
    await userEvent.click(within(dialog).getByRole("button", { name: "確定退回" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "POST", "/approval/reject")).toHaveLength(1));
    const body = JSON.parse(String(requestsTo(fetchImpl, "POST", "/approval/reject")[0]!.init.body));
    expect(body).toEqual({ comment: "請補工時說明" });
    // 重新載入
    await waitFor(() => expect(approvalsCalls).toBe(2));
    await waitFor(() => expect(requestsTo(fetchImpl, "GET", "/history")).toHaveLength(2));
    await waitFor(() => expect(requestsTo(fetchImpl, "GET", "/records/r-1")).toHaveLength(2));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("核准的意見選填：不填也能送出", async () => {
    const fetchImpl = renderDetail(
      { [`POST ${ONE}/approval/approve`]: () => ok({ record: makeRecord(), approvals: emptyApprovals }) },
      decideView,
    );
    await userEvent.click(await screen.findByRole("button", { name: "核准" }));
    await userEvent.click(within(screen.getByRole("dialog", { name: "核准" })).getByRole("button", { name: "確定核准" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "POST", "/approval/approve")).toHaveLength(1));
    expect(JSON.parse(String(requestsTo(fetchImpl, "POST", "/approval/approve")[0]!.init.body))).toEqual({ comment: null });
  });

  it("transition require_comment：意見必填", async () => {
    const fetchImpl = renderDetail({}, submitView);
    await userEvent.click(await screen.findByRole("button", { name: "撤回" }));
    const dialog = screen.getByRole("dialog", { name: "撤回" });
    expect(within(dialog).getByLabelText(/意見/)).toHaveAttribute("aria-required", "true");
    await userEvent.click(within(dialog).getByRole("button", { name: "確定撤回" }));
    expect(within(dialog).getByText("請填寫意見")).toBeInTheDocument();
    expect(requestsTo(fetchImpl, "POST", "/transitions/withdraw")).toHaveLength(0);
  });

  it("transition 依 fields 顯示欄位，必填標示並擋下空值；送出帶 comment 與 values", async () => {
    const fetchImpl = renderDetail(
      { [`POST ${ONE}/transitions/submit`]: () => ok({ record: makeRecord(), approvals: emptyApprovals }) },
      submitView,
      makeRecord({ values: { estimated_hours: null as unknown as string } }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "送出需求" }));
    const dialog = screen.getByRole("dialog", { name: "送出需求" });
    const hours = within(dialog).getByLabelText(/預估工時/);
    expect(hours).toHaveAttribute("aria-required", "true");
    expect(within(dialog).getByLabelText(/意見/)).not.toHaveAttribute("aria-required");
    expect(within(dialog).getByText("送出後會進入簽核流程。")).toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole("button", { name: "確定送出需求" }));
    expect(within(dialog).getByText("這個欄位必填")).toBeInTheDocument();
    expect(requestsTo(fetchImpl, "POST", "/transitions/submit")).toHaveLength(0);

    await userEvent.type(hours, "16");
    await userEvent.type(within(dialog).getByLabelText(/意見/), "麻煩了");
    await userEvent.click(within(dialog).getByRole("button", { name: "確定送出需求" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "POST", "/transitions/submit")).toHaveLength(1));
    expect(JSON.parse(String(requestsTo(fetchImpl, "POST", "/transitions/submit")[0]!.init.body))).toEqual({
      comment: "麻煩了",
      values: { estimated_hours: "16" },
    });
  });

  it("取消關閉對話框、不送出", async () => {
    const fetchImpl = renderDetail({}, decideView);
    await userEvent.click(await screen.findByRole("button", { name: "核准" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(requestsTo(fetchImpl, "POST", "/approval/approve")).toHaveLength(0);
  });
});

describe("錯誤訊息", () => {
  it("409 INVALID_TRANSITION：顯示後端訊息、對話框保留", async () => {
    renderDetail(
      { [`POST ${ONE}/approval/approve`]: () => jsonResponse(apiFail("INVALID_TRANSITION", "這筆資料已不在待簽狀態"), 409) },
      decideView,
    );
    await userEvent.click(await screen.findByRole("button", { name: "核准" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "確定核准" }));
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("這筆資料已不在待簽狀態");
  });

  it("409 APPROVER_INACTIVE：顯示後端訊息", async () => {
    renderDetail(
      { [`POST ${ONE}/approval/approve`]: () => jsonResponse(apiFail("APPROVER_INACTIVE", "其他核准人已停用，無法完成全員同意"), 409) },
      decideView,
    );
    await userEvent.click(await screen.findByRole("button", { name: "核准" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "確定核准" }));
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("其他核准人已停用");
  });

  it("422 APPROVER_UNRESOLVED：顯示訊息與 details 清單", async () => {
    renderDetail(
      {
        [`POST ${ONE}/transitions/withdraw`]: () =>
          jsonResponse(
            {
              success: false,
              error: {
                code: "APPROVER_UNRESOLVED",
                message: "找不到核准人，請聯絡管理者",
                details: [{ step: "manager", group: 0, type: "department_manager", message: "資訊部沒有設定主管" }],
              },
            },
            422,
          ),
      },
      submitView,
    );
    await userEvent.click(await screen.findByRole("button", { name: "撤回" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText(/意見/), "x");
    await userEvent.click(within(dialog).getByRole("button", { name: "確定撤回" }));
    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("找不到核准人，請聯絡管理者");
    expect(alert).toHaveTextContent("資訊部沒有設定主管");
  });

  it("422 VALIDATION_ERROR：訊息放在對應欄位", async () => {
    renderDetail(
      {
        [`POST ${ONE}/transitions/submit`]: () =>
          jsonResponse(
            {
              success: false,
              error: {
                code: "VALIDATION_ERROR",
                message: "資料驗證失敗",
                details: [{ field: "estimated_hours", code: "invalid", message: "預估工時必須大於 0" }],
              },
            },
            422,
          ),
      },
      submitView,
    );
    await userEvent.click(await screen.findByRole("button", { name: "送出需求" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.clear(within(dialog).getByLabelText(/預估工時/));
    await userEvent.type(within(dialog).getByLabelText(/預估工時/), "0");
    await userEvent.click(within(dialog).getByRole("button", { name: "確定送出需求" }));
    expect(await within(dialog).findByText("預估工時必須大於 0")).toBeInTheDocument();
  });
});
