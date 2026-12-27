import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { gate, makePreview, makeReleaseDetail, schemaCheck } from "@/test/release-fixtures";

import { ReleaseRequestDialog } from "./release-request-dialog";

const PREVIEW = "GET /api/v1/applications/a-1/releases/preview";
const CREATE = "POST /api/v1/applications/a-1/releases";

function renderDialog(onClose = vi.fn()) {
  render(<ReleaseRequestDialog applicationId="a-1" versionId="v-2" onClose={onClose} />);
  return onClose;
}

describe("ReleaseRequestDialog", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("開啟時 GET preview，顯示版本、變更類型、核准階段、閘門與服務變更", async () => {
    const api = mockApi({ [PREVIEW]: () => ok(makePreview()) });
    renderDialog();
    const dialog = await screen.findByRole("dialog", { name: "申請發布" });
    await within(dialog).findByText("v1 → v2");
    expect(api.calls[0]!.url.searchParams.get("version_id")).toBe("v-2");
    expect(within(dialog).getByText("程式碼服務")).toBeInTheDocument();
    expect(within(dialog).getByText("Project owner → IT Admin")).toBeInTheDocument();
    const gates = within(dialog).getByRole("list", { name: "閘門檢查" });
    expect(within(gates).getByText("QA 通過")).toBeInTheDocument();
    expect(within(dialog).getByRole("list", { name: "服務變更" })).toHaveTextContent("leave_api");
    expect(within(dialog).getByRole("button", { name: "送出申請" })).toBeEnabled();
  });

  it("第一次發布：標示首次發布", async () => {
    mockApi({ [PREVIEW]: () => ok(makePreview({ base_version: null })) });
    renderDialog();
    expect(await screen.findByText("首次發布 → v2")).toBeInTheDocument();
  });

  it("owner 自動通過：顯示說明", async () => {
    mockApi({ [PREVIEW]: () => ok(makePreview({ owner_auto_approved: true, required_stages: ["it_admin"] })) });
    renderDialog();
    expect(await screen.findByText("你是 Project owner，owner 階段會自動通過。")).toBeInTheDocument();
  });

  it("閘門未通過：醒目標示，不能送出", async () => {
    const api = mockApi({
      [PREVIEW]: () =>
        ok(
          makePreview({
            gates: [gate({ key: "scan", label: "安全掃描", passed: false, message: "有 High 漏洞" })],
            gates_passed: false,
            can_request: false,
          }),
        ),
    });
    renderDialog();
    const dialog = await screen.findByRole("dialog", { name: "申請發布" });
    const item = (await within(dialog).findByText("有 High 漏洞")).closest("li");
    expect(item).toHaveAttribute("data-passed", "false");
    expect(within(item as HTMLElement).getByText("未通過")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "送出申請" })).toBeDisabled();
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("資料結構被擋下：列出 blocked 與建議；retained 列出保留的欄位", async () => {
    mockApi({
      [PREVIEW]: () =>
        ok(
          makePreview({
            schema_blocked: true,
            can_request: false,
            schema_check: schemaCheck({
              status: "rejected",
              blocked: [
                { entity: "leave", field: "days", code: "DROP", message: "不能刪除欄位", suggestion: "改成停用欄位" },
              ],
              retained: [{ entity: "leave", field: "note", message: "舊欄位保留" }],
            }),
          }),
        ),
    });
    renderDialog();
    const dialog = await screen.findByRole("dialog", { name: "申請發布" });
    expect(await within(dialog).findByText("建議：改成停用欄位")).toBeInTheDocument();
    expect(within(dialog).getByText(/不能刪除欄位/)).toBeInTheDocument();
    expect(within(dialog).getByRole("list", { name: "會保留的欄位" })).toHaveTextContent("舊欄位保留");
    expect(within(dialog).getByRole("button", { name: "送出申請" })).toBeDisabled();
  });

  it("已有進行中的申請：給連結", async () => {
    mockApi({ [PREVIEW]: () => ok(makePreview({ in_progress_release_id: "r-9", can_request: false })) });
    renderDialog();
    const link = await screen.findByRole("link", { name: "查看進行中的申請" });
    expect(link).toHaveAttribute("href", "/applications/releases/r-9");
  });

  it("送出：POST 帶 version_id 與說明，成功後顯示「查看申請」連結", async () => {
    const api = mockApi({
      [PREVIEW]: () => ok(makePreview()),
      [CREATE]: () => ok(makeReleaseDetail({ id: "r-77" }), {}, 201),
    });
    const u = userEvent.setup();
    renderDialog();
    await u.type(await screen.findByLabelText("說明（選填）"), "  請假單加欄位 ");
    await u.click(screen.getByRole("button", { name: "送出申請" }));
    expect(await screen.findByRole("link", { name: "查看申請" })).toHaveAttribute("href", "/applications/releases/r-77");
    expect(screen.getByRole("status")).toHaveTextContent("等待 Project owner 核准");
    const post = api.calls.find((c) => c.method === "POST")!;
    expect(JSON.parse(post.body!)).toEqual({ version_id: "v-2", note: "請假單加欄位" });
    expect(screen.getByRole("button", { name: "送出申請" })).toBeDisabled();
  });

  it("Project owner 申請 dsl_only：自動通過並已部署", async () => {
    mockApi({
      [PREVIEW]: () => ok(makePreview()),
      [CREATE]: () => ok(makeReleaseDetail({ id: "r-78", status: "deployed", current_stage: null }), {}, 201),
    });
    renderDialog();
    await userEvent.setup().click(await screen.findByRole("button", { name: "送出申請" }));
    expect(await screen.findByRole("status")).toHaveTextContent("已部署到正式環境");
  });

  it("沒填說明：body 只有 version_id", async () => {
    const api = mockApi({
      [PREVIEW]: () => ok(makePreview()),
      [CREATE]: () => ok(makeReleaseDetail(), {}, 201),
    });
    renderDialog();
    await userEvent.setup().click(await screen.findByRole("button", { name: "送出申請" }));
    await screen.findByRole("link", { name: "查看申請" });
    expect(JSON.parse(api.calls.find((c) => c.method === "POST")!.body!)).toEqual({ version_id: "v-2" });
  });

  it("409：顯示 error.message 與未通過的項目", async () => {
    mockApi({
      [PREVIEW]: () => ok(makePreview()),
      [CREATE]: () =>
        fail(409, "RELEASE_GATES_FAILED", "發布條件未通過", [{ key: "qa", message: "QA 尚未通過" }]),
    });
    renderDialog();
    await userEvent.setup().click(await screen.findByRole("button", { name: "送出申請" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("發布條件未通過");
    expect(alert).toHaveTextContent("QA 尚未通過");
    expect(screen.queryByRole("link", { name: "查看申請" })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "送出申請" })).toBeEnabled());
  });

  it("preview 失敗：顯示錯誤，沒有送出按鈕", async () => {
    mockApi({ [PREVIEW]: () => fail(404, "NOT_FOUND", "找不到版本") });
    renderDialog();
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到版本");
    expect(screen.queryByRole("button", { name: "送出申請" })).not.toBeInTheDocument();
  });

  it("關閉按鈕呼叫 onClose", async () => {
    mockApi({ [PREVIEW]: () => ok(makePreview()) });
    const onClose = renderDialog();
    await screen.findByText("v1 → v2");
    await userEvent.setup().click(screen.getAllByRole("button", { name: "關閉" })[0]!);
    expect(onClose).toHaveBeenCalled();
  });
});
