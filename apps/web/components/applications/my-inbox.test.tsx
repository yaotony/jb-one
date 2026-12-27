import type { MeInbox } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { apiFail, jsonResponse } from "@/test/helpers";
import { clientOptions, ok } from "@/test/project-fixtures";

import { MyInbox } from "./my-inbox";

const asFetch = (fn: unknown) => fn as typeof fetch & ReturnType<typeof vi.fn>;

const inbox: MeInbox = {
  environment: "production",
  pending_total: 3,
  my_apps_count: 1,
  apps: [
    { code: "it_request", name: "IT 工作需求", has_access: true, roles: [{ code: "manager", name: "主管" }], pending_count: 2 },
    { code: "leave", name: "請假", has_access: false, roles: [], pending_count: 1 },
  ],
  items: [
    {
      app: { code: "it_request", name: "IT 工作需求" },
      instance_id: "i-1",
      entity: { code: "work_request", name: "需求單" },
      detail_page: "request_detail",
      record_id: "r-1",
      title: "申請新電腦",
      state: { code: "pending_manager", name: "待主管核准" },
      transition: { code: "submit", name: "送出需求" },
      step: { code: "manager", name: "部門主管核准" },
      requested_by: { id: "u-1", name: "lee" },
      requested_department: { id: "d-1", name: "資訊部" },
      submitted_at: "2026-12-26T01:00:00+00:00",
      pending_since: "2026-12-26T01:00:00+00:00",
    },
    {
      app: { code: "leave", name: "請假" },
      instance_id: "i-2",
      entity: { code: "leave_request", name: "假單" },
      detail_page: null,
      record_id: "r-9",
      title: null,
      state: null,
      transition: { code: "submit", name: "送出" },
      step: { code: "boss", name: "主管" },
      requested_by: { id: "u-2", name: "wang" },
      requested_department: null,
      submitted_at: "2026-12-26T02:00:00+00:00",
      pending_since: "2026-12-26T02:00:00+00:00",
    },
  ],
  unavailable_apps: [],
};

describe("MyInbox", () => {
  it("跨應用列出待簽：應用、記錄、關卡、申請人、送出時間；連到該記錄明細", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok(inbox))));
    render(<MyInbox clientOptions={clientOptions(fetchImpl)} />);

    const table = await screen.findByRole("table", { name: "待簽項目" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("IT 工作需求");
    expect(rows[0]).toHaveTextContent("需求單");
    expect(rows[0]).toHaveTextContent("部門主管核准");
    expect(rows[0]).toHaveTextContent("lee");
    expect(rows[0]).toHaveTextContent("資訊部");
    expect(rows[0]).toHaveTextContent("2026-12-26 09:00");
    expect(within(rows[0]!).getByRole("link", { name: "申請新電腦" })).toHaveAttribute(
      "href",
      "/apps/it_request/request_detail/r-1",
    );
    // 沒有 detail 頁（detail_page 為 null）：只顯示文字，不給連結
    expect(within(rows[1]!).queryByRole("link")).not.toBeInTheDocument();
    expect(rows[1]).toHaveTextContent("（未命名）");
    expect(screen.getByTestId("inbox-total")).toHaveTextContent("共 3 筆等你簽核，先列出最早的 2 筆");
    expect(fetchImpl.mock.calls[0]?.[0]).toBe("http://api.test/api/v1/me/inbox?limit=50");
    expect(screen.queryByTestId("unavailable-apps")).not.toBeInTheDocument();
  });

  it("預設不帶 environment（後端決定），顯示回應的環境；切換後帶 environment 並重新載入", async () => {
    const fetchImpl = asFetch(
      vi.fn(async (url: string) =>
        jsonResponse(ok(String(url).includes("environment=test") ? { ...inbox, environment: "test" } : inbox)),
      ),
    );
    render(<MyInbox clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByRole("table", { name: "待簽項目" });
    const group = screen.getByRole("group", { name: "待簽環境" });
    expect(within(group).getByRole("button", { name: "正式環境" })).toHaveAttribute("aria-pressed", "true");
    expect(within(group).getByRole("button", { name: "測試環境" })).toHaveAttribute("aria-pressed", "false");

    await userEvent.click(within(group).getByRole("button", { name: "測試環境" }));
    await waitFor(() => expect(fetchImpl.mock.calls).toHaveLength(2));
    expect(fetchImpl.mock.calls[1]?.[0]).toBe("http://api.test/api/v1/me/inbox?limit=50&environment=test");
    await waitFor(() =>
      expect(
        within(screen.getByRole("table", { name: "待簽項目" })).getByRole("link", { name: "申請新電腦" }),
      ).toHaveAttribute("href", "/apps/it_request/test/request_detail/r-1"),
    );
    expect(within(group).getByRole("button", { name: "測試環境" })).toHaveAttribute("aria-pressed", "true");
  });

  it("後端選到 test 時（沒有已發布的應用）：連結帶 /test，測試環境鈕為目前選取", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok({ ...inbox, environment: "test" }))));
    render(<MyInbox clientOptions={clientOptions(fetchImpl)} />);
    const table = await screen.findByRole("table", { name: "待簽項目" });
    expect(within(table).getByRole("link", { name: "申請新電腦" })).toHaveAttribute(
      "href",
      "/apps/it_request/test/request_detail/r-1",
    );
    expect(screen.getByRole("button", { name: "測試環境" })).toHaveAttribute("aria-pressed", "true");
  });

  it("unavailable_apps 要提示", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok({ ...inbox, unavailable_apps: ["leave", "other_app"] }))));
    render(<MyInbox clientOptions={clientOptions(fetchImpl)} />);
    const notice = await screen.findByTestId("unavailable-apps");
    expect(notice).toHaveTextContent("請假、other_app");
    expect(screen.getByRole("status")).toHaveTextContent("暫時讀不到");
  });

  it("沒有待簽：空狀態；全部讀不到時仍提示", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(ok({ ...inbox, pending_total: 0, items: [], apps: [], unavailable_apps: ["leave"] })),
      ),
    );
    render(<MyInbox clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByText("目前沒有等你簽核的項目")).toBeInTheDocument();
    expect(screen.getByTestId("unavailable-apps")).toHaveTextContent("leave");
  });

  it("503：顯示錯誤而不是空清單", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(apiFail("RUNTIME_UNAVAILABLE", "應用執行服務暫時無法使用"), 503)));
    render(<MyInbox clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("應用執行服務暫時無法使用");
    expect(screen.queryByText("目前沒有等你簽核的項目")).not.toBeInTheDocument();
  });
});
