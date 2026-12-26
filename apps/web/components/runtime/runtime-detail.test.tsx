import type { Dsl, RuntimeManifest, RuntimeRecord } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import { emptyApprovals, historyFixture, makeRecord, manifest, ok, requestsTo, routedFetch, RT } from "@/test/runtime-fixtures";

import { historyActionLabel, RuntimeDetailPage } from "./runtime-detail";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const ONE = `${RT}/entities/work_request/records/r-1`;
const detailPage = manifest.pages[2] as Dsl.DetailPage;

function renderDetail(
  options: {
    record?: RuntimeRecord;
    page?: Dsl.DetailPage;
    routes?: Record<string, () => Response>;
  } = {},
) {
  const fetchImpl = routedFetch({
    [`GET ${ONE}`]: () => ok(options.record ?? makeRecord()),
    [`GET ${ONE}/history`]: () => ok(historyFixture),
    [`GET ${ONE}/approvals`]: () => ok(emptyApprovals),
    ...options.routes,
  });
  const page = options.page ?? detailPage;
  const m: RuntimeManifest = { ...manifest, pages: [manifest.pages[0]!, manifest.pages[1]!, page] };
  render(
    <RuntimeDetailPage code="it_request" manifest={m} page={page} recordId="r-1" clientOptions={clientOptions(fetchImpl)} />,
  );
  return fetchImpl;
}

beforeEach(() => {
  router.push.mockClear();
});

describe("RuntimeDetailPage", () => {
  it("標題是 title_field 的值，加上狀態膠囊；sections 顯示欄位值", async () => {
    renderDetail();
    const heading = await screen.findByRole("heading", { level: 1 });
    expect(heading).toHaveTextContent("申請新電腦");
    expect(within(heading).getByText("草稿")).toHaveAttribute("data-slot", "pill");

    const basic = screen.getByRole("region", { name: "基本資料" });
    const term = (name: string) => within(basic).getByText(name, { selector: "dt" }).nextElementSibling;
    expect(term("需求分類")).toHaveTextContent("新系統開發");
    expect(term("申請人")).toHaveTextContent("lee");
    expect(term("申請部門")).toHaveTextContent("資訊部");
    expect(term("建立時間")).toHaveTextContent("2026-12-26 11:00");

    const content = screen.getByRole("region", { name: "需求內容" });
    const cell = (name: string) => within(content).getByText(name, { selector: "dt" }).nextElementSibling;
    expect(within(cell("預估工時") as HTMLElement).getByText("12.5")).toHaveClass("data");
    expect(cell("期望完成日")).toHaveTextContent("2027-01-10");
    expect(cell("處理人員")).toHaveTextContent("wang");
    expect(cell("急件")).toHaveTextContent("否");
    expect(cell("結案時間")).toHaveTextContent("—");
    // asset 的值是 null：顯示 —；display 為 null 不影響
    expect(cell("相關資產")).toHaveTextContent("—");
  });

  it("異動紀錄時間軸：誰、何時、動作與欄位前後值", async () => {
    const fetchImpl = renderDetail();
    const history = await screen.findByRole("region", { name: "異動紀錄" });
    await within(history).findByText("lee");
    expect(requestsTo(fetchImpl, "GET", "/history")).toHaveLength(1);

    const [created, updated] = within(history).getAllByRole("listitem").filter((li) => li.querySelector("p"));
    expect(created).toHaveTextContent("lee");
    expect(created).toHaveTextContent("2026-12-26 11:00");
    expect(created).toHaveTextContent("建立");
    expect(created).toHaveTextContent("需求標題：— → 申請新電腦");

    expect(updated).toHaveTextContent("系統");
    expect(updated).toHaveTextContent("2026-12-26 14:30");
    expect(updated).toHaveTextContent("修改");
    expect(updated).toHaveTextContent("處理人員：wang → chen");
    expect(updated).toHaveTextContent("預估工時：8.0 → 12.5");
  });

  it("show_history 不是 true 時不顯示異動紀錄、也不請求 history", async () => {
    const fetchImpl = renderDetail({ page: { ...detailPage, show_history: false } });
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByText("異動紀錄")).not.toBeInTheDocument();
    expect(requestsTo(fetchImpl, "GET", "/history")).toHaveLength(0);
  });

  it("有 update／delete：渲染「編輯」連到 form 頁與「刪除」", async () => {
    renderDetail();
    expect(await screen.findByRole("link", { name: "編輯" })).toHaveAttribute("href", "/apps/it_request/request_form/r-1");
    expect(screen.getByRole("button", { name: "刪除" })).toBeInTheDocument();
  });

  it("沒有 update／delete 權限：不渲染按鈕", async () => {
    renderDetail({ record: makeRecord({ actions: [] }) });
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("link", { name: "編輯" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "刪除" })).not.toBeInTheDocument();
  });

  it("刪除需要頁面內確認，確認後送出 DELETE 並導回列表", async () => {
    const fetchImpl = renderDetail({
      routes: { [`DELETE ${ONE}`]: () => ok({ id: "r-1", deleted_at: "2026-12-26T04:00:00+00:00" }) },
    });
    await userEvent.click(await screen.findByRole("button", { name: "刪除" }));
    const dialog = screen.getByRole("alertdialog");
    expect(requestsTo(fetchImpl, "DELETE", "/records/r-1")).toHaveLength(0);

    await userEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "刪除" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確定刪除" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "DELETE", "/records/r-1")).toHaveLength(1));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/apps/it_request/request_list"));
  });

  it("409：顯示錯誤，不導頁", async () => {
    renderDetail({
      routes: { [`DELETE ${ONE}`]: () => jsonResponse(apiFail("RECORD_NOT_EDITABLE", "這筆資料目前的狀態不能刪除"), 409) },
    });
    await userEvent.click(await screen.findByRole("button", { name: "刪除" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確定刪除" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("這筆資料目前的狀態不能刪除");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("404：找不到這筆資料", async () => {
    renderDetail({ routes: { [`GET ${ONE}`]: () => jsonResponse(apiFail("NOT_FOUND", "找不到這筆資料"), 404) } });
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這筆資料");
  });
});

describe("historyActionLabel", () => {
  const entity = { ...manifest.entities[0]!, transitions: [{ code: "submit", name: "送出", from: ["draft"], to: "pending_manager" }] };
  const base = { id: 1, actor: null, changes: [], comment: null, transition: null, step: null, created_at: "2026-12-26T00:00:00+00:00" };

  it("CRUD 用固定標籤", () => {
    expect(historyActionLabel({ ...base, action: "create", from_state: null, to_state: "draft" }, entity)).toBe("建立");
    expect(historyActionLabel({ ...base, action: "update", from_state: "draft", to_state: "draft" }, entity)).toBe("修改");
    expect(historyActionLabel({ ...base, action: "delete", from_state: "draft", to_state: null }, entity)).toBe("刪除");
  });

  it("簽核動作（#84）：transition、submit、approve、reject 帶 transition／step 名稱", () => {
    const transition = { code: "start", name: "開始處理" };
    const step = { code: "manager", name: "部門主管核准" };
    expect(historyActionLabel({ ...base, action: "transition", transition, from_state: "a", to_state: "b" }, entity)).toBe("開始處理");
    expect(historyActionLabel({ ...base, action: "submit", transition: { code: "submit", name: "送出需求" }, from_state: "draft", to_state: "pending_manager" }, entity)).toBe("送出簽核（送出需求）");
    expect(historyActionLabel({ ...base, action: "approve", step, from_state: "pending_manager", to_state: "closed" }, entity)).toBe("核准（部門主管核准）");
    expect(historyActionLabel({ ...base, action: "reject", step, from_state: "pending_manager", to_state: "draft" }, entity)).toBe("退回（部門主管核准）");
  });

  it("沒帶 transition／step 時：找 transition 名稱，找不到依狀態變化，最後顯示原字串", () => {
    expect(historyActionLabel({ ...base, action: "transition:submit", from_state: "draft", to_state: "pending_manager" }, entity)).toBe("送出");
    expect(historyActionLabel({ ...base, action: "approve", from_state: "pending_manager", to_state: "closed" }, entity)).toBe("核准");
    expect(historyActionLabel({ ...base, action: "comment", from_state: "draft", to_state: "draft" }, entity)).toBe("comment");
  });
});
