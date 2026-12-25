import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, errorBody, listBody, makeProject } from "@/test/project-fixtures";
import { ProjectsList } from "./projects-list";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects" }));

const asFetch = (fn: unknown) => fn as typeof fetch & ReturnType<typeof vi.fn>;
const urlOf = (fetchImpl: ReturnType<typeof vi.fn>, call: number) =>
  new URL((fetchImpl.mock.calls[call] as unknown as [string])[0]);

describe("ProjectsList", () => {
  it("載入中顯示 loading", () => {
    const pending = asFetch(vi.fn(() => new Promise<Response>(() => {})));
    render(<ProjectsList clientOptions={clientOptions(pending)} />);
    expect(screen.getByRole("status")).toHaveTextContent("正在載入專案");
  });

  it("顯示表格、狀態膠囊、連到明細頁與建立頁", async () => {
    const fetchImpl = asFetch(
      vi.fn(async () =>
        jsonResponse(
          listBody([
            makeProject(),
            makeProject({ id: "p-2", name: "報價系統", status: "published", member_count: 5, department: { id: "d-2", code: "sales", name: "業務部" } }),
          ]),
        ),
      ),
    );
    render(<ProjectsList clientOptions={clientOptions(fetchImpl)} />);

    const link = await screen.findByRole("link", { name: "請假系統" });
    expect(link).toHaveAttribute("href", "/projects/p-1");
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText("進行中")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("人資部")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("已發布")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("5")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "建立專案" })).toHaveAttribute("href", "/projects/new");
    expect(urlOf(fetchImpl, 0).searchParams.get("status")).toBeNull();
  });

  it("沒有專案：明講沒有資料，不放假資料", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(listBody([]))));
    render(<ProjectsList clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByText("你還沒有可見的專案")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "分頁" })).not.toBeInTheDocument();
  });

  it("狀態 chip：按下帶 status 重新查詢，再按一次取消", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(listBody([makeProject({ status: "archived" })]))));
    render(<ProjectsList clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByRole("table");

    const chip = screen.getByRole("button", { name: "已封存" });
    expect(chip).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(chip);
    expect(await screen.findByText("已封存", { selector: ".pill" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "已封存" })).toHaveAttribute("aria-pressed", "true");
    expect(urlOf(fetchImpl, 1).searchParams.get("status")).toBe("archived");
    expect(urlOf(fetchImpl, 1).searchParams.get("page")).toBe("1");

    await userEvent.click(screen.getByRole("button", { name: "已封存" }));
    await screen.findByRole("table");
    expect(urlOf(fetchImpl, 2).searchParams.get("status")).toBeNull();
  });

  it("篩選後沒有結果：顯示該狀態的空狀態", async () => {
    const fetchImpl = asFetch(
      vi
        .fn()
        .mockResolvedValueOnce(jsonResponse(listBody([makeProject()])))
        .mockResolvedValueOnce(jsonResponse(listBody([]))),
    );
    render(<ProjectsList clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByRole("table");
    await userEvent.click(screen.getByRole("button", { name: "已發布" }));
    expect(await screen.findByText("沒有已發布的專案")).toBeInTheDocument();
  });

  it("分頁：下一頁、上一頁帶 page 參數，邊界按鈕停用", async () => {
    const fetchImpl = asFetch(
      vi.fn(async (input: RequestInfo | URL) => {
        const page = Number(new URL(String(input)).searchParams.get("page"));
        return jsonResponse(listBody([makeProject({ id: `p-${page}`, name: `專案第${page}頁` })], { page, total: 45 }));
      }),
    );
    render(<ProjectsList clientOptions={clientOptions(fetchImpl)} />);
    await screen.findByText("專案第1頁");
    const pager = screen.getByRole("navigation", { name: "分頁" });
    expect(pager).toHaveTextContent("第 1／3 頁，共 45 筆");
    expect(within(pager).getByRole("button", { name: "上一頁" })).toBeDisabled();

    await userEvent.click(within(pager).getByRole("button", { name: "下一頁" }));
    await screen.findByText("專案第2頁");
    expect(urlOf(fetchImpl, 1).searchParams.get("page")).toBe("2");

    await userEvent.click(within(screen.getByRole("navigation", { name: "分頁" })).getByRole("button", { name: "下一頁" }));
    await screen.findByText("專案第3頁");
    expect(within(screen.getByRole("navigation", { name: "分頁" })).getByRole("button", { name: "下一頁" })).toBeDisabled();

    await userEvent.click(within(screen.getByRole("navigation", { name: "分頁" })).getByRole("button", { name: "上一頁" }));
    await screen.findByText("專案第2頁");
  });

  it("401（refresh 也失敗）：顯示請重新登入；按重試再打一次", async () => {
    let listCalls = 0;
    const fetchImpl = asFetch(
      vi.fn(async (input: RequestInfo | URL) => {
        const path = new URL(String(input)).pathname;
        if (path === "/api/v1/auth/refresh") return jsonResponse(errorBody("UNAUTHORIZED", "登入已失效"), 401);
        listCalls += 1;
        return listCalls === 1
          ? jsonResponse(errorBody("UNAUTHORIZED", "請先登入"), 401)
          : jsonResponse(listBody([makeProject()]));
      }),
    );
    render(<ProjectsList clientOptions={clientOptions(fetchImpl)} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("無法載入專案列表");
    expect(alert).toHaveTextContent("重新登入");

    await userEvent.click(screen.getByRole("button", { name: "重試" }));
    expect(await screen.findByRole("link", { name: "請假系統" })).toBeInTheDocument();
    expect(listCalls).toBe(2);
  });

  it("網路錯誤與格式錯誤都顯示錯誤狀態", async () => {
    const network = asFetch(
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    const { unmount } = render(<ProjectsList clientOptions={clientOptions(network)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("無法連線到後端");
    unmount();

    const wrongShape = asFetch(vi.fn(async () => jsonResponse({ success: true, data: { status: "ready" }, meta: {} })));
    render(<ProjectsList clientOptions={clientOptions(wrongShape)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("格式不正確");
  });
});
