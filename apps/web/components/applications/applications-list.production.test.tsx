import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { mockApi, ok } from "@/test/admin-helpers";
import { makeApplication } from "@/test/application-fixtures";

import { ApplicationsList } from "./applications-list";

vi.mock("next/navigation", () => ({ usePathname: () => "/applications" }));
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions: [] }, signOut: async () => {} }),
}));

const page = (total: number) => ({ page: 1, page_size: 20, total });

const published = makeApplication({
  id: "a-pub",
  code: "leave",
  name: "請假系統",
  status: "published",
  current_version_id: "v-3",
  current_version: 3,
  production_environment_status: "succeeded",
  environments: {
    test: null,
    production: {
      version_id: "v-3",
      version: 3,
      published_at: "2026-12-20T02:00:00Z",
      last_deployment: { id: "d-1", status: "succeeded", triggered_by: "release", completed_at: "2026-12-26T03:00:00Z" },
    },
  },
});
const rolledBack = makeApplication({
  id: "a-rb",
  code: "expense",
  name: "費用申請",
  status: "published",
  current_version_id: "v-1",
  current_version: 1,
  production_environment_status: "succeeded",
  environments: {
    test: null,
    production: {
      version_id: "v-1",
      version: 1,
      published_at: "2026-12-20T02:00:00Z",
      last_deployment: { id: "d-2", status: "succeeded", triggered_by: "auto_rollback", completed_at: "2026-12-26T03:00:00Z" },
    },
  },
});

describe("應用列表：正式環境欄與篩選（P5-f #78）", () => {
  beforeEach(() => vi.unstubAllGlobals());

  it("新增「正式版本」「正式環境狀態」兩欄；未發布顯示「尚未發布」，自動回復另行標示", async () => {
    mockApi({
      "GET /api/v1/applications": () => ok([makeApplication(), published, rolledBack], page(3)),
    });
    render(<ApplicationsList mine={false} />);
    const table = await screen.findByRole("table", { name: "應用列表" });
    expect(within(table).getByRole("columnheader", { name: "正式版本" })).toBeInTheDocument();
    expect(within(table).getByRole("columnheader", { name: "正式環境狀態" })).toBeInTheDocument();
    // 既有的測試環境欄位保留
    expect(within(table).getByRole("columnheader", { name: "目前測試版本" })).toBeInTheDocument();
    expect(within(table).getByRole("columnheader", { name: "測試環境狀態" })).toBeInTheDocument();

    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[0]!).getAllByText("尚未發布")).toHaveLength(2);
    expect(within(rows[1]!).getByText("v3")).toHaveClass("text-right");
    // 測試環境與正式環境各一個「已部署」，正式環境的在後面
    expect(within(rows[1]!).getAllByText("已部署")).toHaveLength(2);
    expect(within(rows[1]!).queryByText("自動回復")).not.toBeInTheDocument();
    expect(within(rows[2]!).getByText("自動回復")).toBeInTheDocument();
  });

  it("依「已發布／未發布」篩選：帶 published 參數並回到第 1 頁", async () => {
    const api = mockApi({ "GET /api/v1/applications": () => ok([makeApplication()], page(45)) });
    const u = userEvent.setup();
    render(<ApplicationsList mine={false} />);
    await screen.findByRole("table", { name: "應用列表" });
    expect(api.calls.at(-1)!.url.searchParams.has("published")).toBe(false);

    await u.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(api.calls.at(-1)!.url.searchParams.get("page")).toBe("2"));

    await u.selectOptions(screen.getByLabelText("正式環境"), "yes");
    await waitFor(() => expect(api.calls.at(-1)!.url.searchParams.get("published")).toBe("true"));
    expect(api.calls.at(-1)!.url.searchParams.get("page")).toBe("1");

    await u.selectOptions(screen.getByLabelText("正式環境"), "no");
    await waitFor(() => expect(api.calls.at(-1)!.url.searchParams.get("published")).toBe("false"));
  });

  it("篩選後沒有結果：顯示「沒有符合條件的應用」", async () => {
    mockApi({
      "GET /api/v1/applications": ({ url }) =>
        url.searchParams.get("published") === "true" ? ok([], page(0)) : ok([makeApplication()], page(1)),
    });
    const u = userEvent.setup();
    render(<ApplicationsList mine={false} />);
    await screen.findByRole("table", { name: "應用列表" });
    await u.selectOptions(screen.getByLabelText("正式環境"), "yes");
    expect(await screen.findByText("沒有符合條件的應用")).toBeInTheDocument();
  });
});
