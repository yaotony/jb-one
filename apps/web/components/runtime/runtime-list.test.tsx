import type { Dsl, RuntimeManifest } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { clientOptions } from "@/test/project-fixtures";
import { listResponse, makeRecord, manifest, ok, requestsTo, routedFetch, RT } from "@/test/runtime-fixtures";

import { RuntimeListPage } from "./runtime-list";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const LIST = `GET ${RT}/entities/work_request/records`;
const listPage = manifest.pages[0] as Dsl.ListPage;

const rows = [
  makeRecord(),
  makeRecord({
    id: "r-2",
    values: { title: "報表需求", state: "pending_manager", expected_date: null, assignee: null, progress: 0 },
    display: { assignee: null, created_by: "lee", created_department_id: "資訊部" },
    actions: [],
  }),
];

function renderList(options: { manifest?: RuntimeManifest; routes?: Record<string, () => Response> } = {}) {
  const fetchImpl = routedFetch({ [LIST]: () => listResponse(rows), ...options.routes });
  render(
    <RuntimeListPage
      code="it_request"
      manifest={options.manifest ?? manifest}
      page={listPage}
      clientOptions={clientOptions(fetchImpl)}
    />,
  );
  return fetchImpl;
}

function lastListParams(fetchImpl: ReturnType<typeof vi.fn>) {
  const calls = requestsTo(fetchImpl, "GET", "/entities/work_request/records");
  return calls[calls.length - 1]!.url.searchParams;
}

beforeEach(() => {
  router.push.mockClear();
});

describe("RuntimeListPage", () => {
  it("依 columns 渲染欄頭與格式化的值", async () => {
    const fetchImpl = renderList();
    await screen.findByText("申請新電腦");

    const headers = screen.getAllByRole("columnheader").map((th) => th.textContent);
    expect(headers).toEqual([
      "需求標題",
      "需求分類",
      "狀態",
      "預估工時",
      "期望完成日",
      "處理人員",
      "進度（%）",
      "建立時間",
      "操作",
    ]);

    const [first, second] = screen.getAllByRole("row").slice(1);
    const cells = within(first!).getAllByRole("cell");
    expect(cells[1]).toHaveTextContent("新系統開發");
    const pill = within(cells[2]!).getByText("草稿");
    expect(pill).toHaveAttribute("data-slot", "pill");
    expect(pill).toHaveAttribute("data-tone", "gray");
    expect(within(cells[3]!).getByText("12.5")).toHaveClass("data");
    expect(cells[3]).toHaveClass("text-right");
    expect(within(cells[4]!).getByText("2027-01-10")).toHaveClass("data");
    expect(cells[5]).toHaveTextContent("wang");
    expect(cells[7]).toHaveTextContent("2026-12-26 11:00");

    const cells2 = within(second!).getAllByRole("cell");
    expect(within(cells2[2]!).getByText("待主管核准")).toHaveAttribute("data-tone", "warn");
    expect(cells2[4]).toHaveTextContent("—");
    expect(cells2[5]).toHaveTextContent("—");

    const [url] = fetchImpl.mock.calls[0] as unknown as [string];
    expect(url).toContain(`${RT}/entities/work_request/records?`);
    const params = new URL(url).searchParams;
    expect(params.get("env")).toBe("test");
    expect(params.get("list_page")).toBe("request_list");
  });

  it("display 為 null 但有值時顯示「無法檢視」", async () => {
    renderList({
      routes: {
        [LIST]: () => listResponse([makeRecord({ values: { assignee: "u-9" }, display: { assignee: null } })]),
      },
    });
    expect(await screen.findByText("無法檢視")).toBeInTheDocument();
  });

  it("篩選列的 select 變更後，請求帶 filter[category]，並回到第 1 頁", async () => {
    const fetchImpl = renderList();
    await screen.findByText("申請新電腦");
    await userEvent.selectOptions(screen.getByLabelText("需求分類"), "report");
    await waitFor(() => expect(lastListParams(fetchImpl).getAll("filter[category]")).toEqual(["report"]));
    expect(lastListParams(fetchImpl).get("page")).toBe("1");
  });

  it("範圍篩選的第一格（起）帶篩選欄位的 id，讓欄位標籤指得到", async () => {
    renderList();
    const from = await screen.findByLabelText("期望完成日（起）");
    expect(from).toHaveAttribute("id", "filter-expected_date");
    expect(screen.getByLabelText("期望完成日（迄）")).not.toHaveAttribute("id");
  });

  it("狀態篩選的選項來自簽核流程的狀態", async () => {
    renderList();
    await screen.findByText("申請新電腦");
    const select = screen.getByLabelText("狀態");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "全部",
      "草稿",
      "待主管核准",
      "已結案",
    ]);
  });

  it("搜尋框 Enter 送出後請求帶 q", async () => {
    const fetchImpl = renderList();
    await screen.findByText("申請新電腦");
    await userEvent.type(screen.getByRole("searchbox"), "電腦{Enter}");
    await waitFor(() => expect(lastListParams(fetchImpl).get("q")).toBe("電腦"));
  });

  it("沒有 search_fields 時不渲染搜尋框", async () => {
    const noSearch: RuntimeManifest = {
      ...manifest,
      pages: [{ ...listPage, search_fields: [] }, ...manifest.pages.slice(1)],
    };
    const fetchImpl = routedFetch({ [LIST]: () => listResponse(rows) });
    render(
      <RuntimeListPage
        code="it_request"
        manifest={noSearch}
        page={noSearch.pages[0] as Dsl.ListPage}
        clientOptions={clientOptions(fetchImpl)}
      />,
    );
    await screen.findByText("申請新電腦");
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  });

  it("分頁列顯示總數，下一頁送出 page=2", async () => {
    const fetchImpl = renderList({ routes: { [LIST]: () => listResponse(rows, { total: 45 }) } });
    await screen.findByText("申請新電腦");
    expect(screen.getByText(/共/).closest("p")).toHaveTextContent("共 45 筆・第 1／3 頁");
    expect(screen.getByRole("button", { name: "上一頁" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(lastListParams(fetchImpl).get("page")).toBe("2"));
    expect(screen.getByText(/共/).closest("p")).toHaveTextContent("第 2／3 頁");
  });

  it("沒有資料：目前沒有資料", async () => {
    renderList({ routes: { [LIST]: () => listResponse([]) } });
    expect(await screen.findByText("目前沒有資料")).toBeInTheDocument();
  });

  it("403：顯示沒有權限", async () => {
    renderList({
      routes: {
        [LIST]: () =>
          new Response(JSON.stringify({ success: false, error: { code: "FORBIDDEN", message: "沒有權限", details: [] } }), {
            status: 403,
          }),
      },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("你沒有檢視這類資料的權限");
  });

  it("有 create 權限且有 form 頁：渲染「新增」連到 form 頁", async () => {
    renderList();
    await screen.findByText("申請新電腦");
    expect(screen.getByRole("link", { name: "新增" })).toHaveAttribute("href", "/apps/it_request/request_form");
  });

  it("沒有 create 權限：不渲染「新增」", async () => {
    const readOnly: RuntimeManifest = {
      ...manifest,
      entities: manifest.entities.map((entity) =>
        entity.code === "work_request" ? { ...entity, actions: ["read"] } : entity,
      ),
    };
    renderList({ manifest: readOnly });
    await screen.findByText("申請新電腦");
    expect(screen.queryByRole("link", { name: "新增" })).not.toBeInTheDocument();
  });

  it("列操作依 record.actions 渲染；點列導向 detail 頁", async () => {
    renderList();
    await screen.findByText("申請新電腦");
    const [first, second] = screen.getAllByRole("row").slice(1);

    expect(within(first!).getByRole("link", { name: "檢視" })).toHaveAttribute("href", "/apps/it_request/request_detail/r-1");
    expect(within(first!).getByRole("link", { name: "編輯" })).toHaveAttribute("href", "/apps/it_request/request_form/r-1");
    expect(within(first!).getByRole("button", { name: "刪除" })).toBeInTheDocument();

    expect(within(second!).getByRole("link", { name: "檢視" })).toBeInTheDocument();
    expect(within(second!).queryByRole("link", { name: "編輯" })).not.toBeInTheDocument();
    expect(within(second!).queryByRole("button", { name: "刪除" })).not.toBeInTheDocument();

    await userEvent.click(within(first!).getByText("申請新電腦"));
    expect(router.push).toHaveBeenCalledWith("/apps/it_request/request_detail/r-1");
  });

  it("沒有 detail 頁：列不可點、不渲染「檢視」", async () => {
    const noDetail: RuntimeManifest = { ...manifest, pages: manifest.pages.filter((page) => page.type !== "detail") };
    renderList({ manifest: noDetail });
    await screen.findByText("申請新電腦");
    const [first] = screen.getAllByRole("row").slice(1);
    expect(within(first!).queryByRole("link", { name: "檢視" })).not.toBeInTheDocument();
    await userEvent.click(within(first!).getByText("申請新電腦"));
    expect(router.push).not.toHaveBeenCalled();
  });

  it("刪除要頁面內確認，確認後送出 DELETE 並重新載入", async () => {
    const fetchImpl = renderList({
      routes: { [`DELETE ${RT}/entities/work_request/records/r-1`]: () => ok({ id: "r-1", deleted_at: "x" }) },
    });
    await screen.findByText("申請新電腦");
    await userEvent.click(within(screen.getAllByRole("row")[1]!).getByRole("button", { name: "刪除" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("確定要刪除「申請新電腦」？");
    expect(requestsTo(fetchImpl, "DELETE", "/records/r-1")).toHaveLength(0);

    await userEvent.click(within(dialog).getByRole("button", { name: "確定刪除" }));
    await waitFor(() => expect(requestsTo(fetchImpl, "DELETE", "/records/r-1")).toHaveLength(1));
    await waitFor(() => expect(requestsTo(fetchImpl, "GET", "/entities/work_request/records")).toHaveLength(2));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });
});
