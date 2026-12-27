import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ReleasesPage from "@/app/applications/releases/page";
import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeRelease } from "@/test/release-fixtures";

import { compareHref } from "./release-board";

vi.mock("next/navigation", () => ({ usePathname: () => "/applications/releases" }));

const LIST = "GET /api/v1/releases";
const page = (total: number, p = 1) => ({ page: p, page_size: 20, total });

describe("發布核准頁 /applications/releases", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("預設「待我核准」：awaiting_me=true，列出每筆的欄位", async () => {
    const api = mockApi({
      [LIST]: () =>
        ok(
          [
            makeRelease(),
            makeRelease({
              id: "r-2",
              application: { id: "a-2", code: "leave", name: "請假系統", project_id: "p-2" },
              base_version: null,
              change_class: "destructive",
              current_stage: "it_admin",
              status: "owner_approved",
              scan_status: "not_applicable",
              qa_status: "passed",
            }),
          ],
          page(2),
        ),
    });
    render(await ReleasesPage({}));
    expect(screen.getByRole("heading", { level: 1, name: "發布核准" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "發布申請列表" });
    expect(api.calls[0]!.url.searchParams.get("awaiting_me")).toBe("true");
    expect(screen.getByRole("tab", { name: "待我核准" })).toHaveAttribute("aria-selected", "true");

    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    const first = rows[0]!;
    expect(within(first).getByRole("link", { name: "IT 需求單" })).toHaveAttribute("href", "/applications/releases/r-1");
    expect(first).toHaveTextContent("v1 → v2");
    expect(first).toHaveTextContent("程式碼服務");
    expect(first).toHaveTextContent("待 owner 核准");
    expect(first).toHaveTextContent("等 Project owner");
    expect(first).toHaveTextContent("alice");
    expect(within(first).getByText("通過")).toBeInTheDocument();
    expect(within(first).getByText("未通過")).toBeInTheDocument();
    expect(within(first).getByRole("link", { name: "比較版本" })).toHaveAttribute(
      "href",
      "/applications/a-1?tab=versions&from=v-1&to=v-2",
    );
    const second = rows[1]!;
    expect(second).toHaveTextContent("首次發布 → v2");
    expect(second).toHaveTextContent("破壞性變更");
    expect(second).toHaveTextContent("等 IT Admin");
    expect(within(second).queryByRole("link", { name: "比較版本" })).not.toBeInTheDocument();
  });

  it("切到「全部」：不帶 awaiting_me，並回到第 1 頁", async () => {
    const api = mockApi({ [LIST]: () => ok([makeRelease({ status: "deployed", current_stage: null })], page(1)) });
    render(await ReleasesPage({}));
    await screen.findByRole("table", { name: "發布申請列表" });
    await userEvent.setup().click(screen.getByRole("tab", { name: "全部" }));
    await screen.findByText("已部署");
    const last = api.calls[api.calls.length - 1]!;
    expect(last.url.searchParams.has("awaiting_me")).toBe(false);
    expect(last.url.searchParams.get("page")).toBe("1");
    expect(screen.getByRole("tab", { name: "全部" })).toHaveAttribute("aria-selected", "true");
  });

  it("?tab=all 直接開在「全部」", async () => {
    const api = mockApi({ [LIST]: () => ok([], page(0)) });
    render(await ReleasesPage({ searchParams: Promise.resolve({ tab: "all" }) }));
    expect(await screen.findByText("還沒有發布申請")).toBeInTheDocument();
    expect(api.calls[0]!.url.searchParams.has("awaiting_me")).toBe(false);
  });

  it("待我核准沒有資料：空狀態", async () => {
    mockApi({ [LIST]: () => ok([], page(0)) });
    render(await ReleasesPage({}));
    expect(await screen.findByText("目前沒有等你核准的申請")).toBeInTheDocument();
  });

  it("分頁器：下一頁帶 page=2", async () => {
    const api = mockApi({ [LIST]: () => ok([makeRelease()], page(45)) });
    render(await ReleasesPage({}));
    await screen.findByRole("table", { name: "發布申請列表" });
    await userEvent.setup().click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(api.calls.some((c) => c.url.searchParams.get("page") === "2")).toBe(true));
  });

  it("載入失敗：顯示錯誤", async () => {
    mockApi({ [LIST]: () => fail(500, "INTERNAL_ERROR", "伺服器錯誤") });
    render(await ReleasesPage({}));
    expect(await screen.findByRole("alert")).toHaveTextContent("伺服器錯誤");
  });
});

describe("compareHref", () => {
  it("第一次發布沒有比較連結", () => {
    expect(compareHref(makeRelease({ base_version: null }))).toBeNull();
  });
});
