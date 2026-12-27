import type { Application, Project, ProjectMember } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeApplication } from "@/test/application-fixtures";
import { jsonResponse } from "@/test/helpers";
import { clientOptions, errorBody, makeMember, makeProject, ok } from "@/test/project-fixtures";
import { ProjectDetail } from "./project-detail";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1" }));

interface World {
  project: Project;
  members: ProjectMember[];
  calls: { method: string; path: string; body: unknown }[];
  failNext?: { status: number; code: string; message: string };
  /** 專案對應的應用；null 代表 `/projects/p-1/application` 回 404。 */
  application?: Application | null;
}

/** 假後端：依 method＋path 回應，並記錄呼叫，讓測試檢查實際送出的請求。 */
function fakeBackend(world: World) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    world.calls.push({ method, path, body });

    if (world.failNext && method !== "GET") {
      const { status, code, message } = world.failNext;
      world.failNext = undefined;
      return jsonResponse(errorBody(code, message), status);
    }
    if (path === "/api/v1/projects/p-1/application" && method === "GET") {
      return world.application
        ? jsonResponse(ok(world.application))
        : jsonResponse(errorBody("NOT_FOUND", "找不到這個應用"), 404);
    }
    if (path === "/api/v1/projects/p-1" && method === "GET") return jsonResponse(ok(world.project));
    if (path === "/api/v1/projects/p-1" && method === "PATCH") {
      world.project = { ...world.project, ...body };
      return jsonResponse(ok(world.project));
    }
    if (path === "/api/v1/projects/p-1" && method === "DELETE") {
      world.project = { ...world.project, status: "archived" };
      return jsonResponse(ok(world.project));
    }
    if (path === "/api/v1/projects/p-1/members" && method === "GET") return jsonResponse(ok(world.members));
    if (path === "/api/v1/projects/p-1/members" && method === "POST") {
      const member = makeMember({ user_id: "u-9", employee_no: body.employee_no, username: "carol", role: "member" });
      world.members = [...world.members, member];
      return jsonResponse(ok(member), 201);
    }
    if (path.startsWith("/api/v1/projects/p-1/members/") && method === "DELETE") {
      const userId = path.split("/").pop();
      world.members = world.members.filter((m) => m.user_id !== userId);
      return jsonResponse(ok({ message: "已移出專案" }));
    }
    return jsonResponse(errorBody("NOT_FOUND", "找不到請求的資源"), 404);
  }) as unknown as typeof fetch;
}

const newWorld = (overrides: Partial<World> = {}): World => ({
  project: makeProject(),
  members: [makeMember(), makeMember({ user_id: "u-2", employee_no: "E002", username: "bob", role: "member", email: "bob@example.com" })],
  calls: [],
  ...overrides,
});

const renderDetail = (world: World) =>
  render(<ProjectDetail projectId="p-1" clientOptions={clientOptions(fakeBackend(world))} />);

describe("ProjectDetail", () => {
  it("載入中顯示 loading", () => {
    const pending = vi.fn(() => new Promise<Response>(() => {})) as unknown as typeof fetch;
    render(<ProjectDetail projectId="p-1" clientOptions={clientOptions(pending)} />);
    expect(screen.getByRole("status")).toHaveTextContent("正在載入專案");
  });

  it("顯示資訊、成員表格與右側「誰看得到這個專案」", async () => {
    renderDetail(newWorld());

    expect(await screen.findByRole("heading", { level: 1, name: "請假系統" })).toBeInTheDocument();
    const info = screen.getByRole("region", { name: "專案資訊" });
    expect(within(info).getByText("進行中")).toBeInTheDocument();
    expect(within(info).getByText("人資部")).toBeInTheDocument();
    expect(within(info).getByText("人資部的請假申請與簽核")).toBeInTheDocument();

    const members = screen.getByRole("region", { name: /專案成員/ });
    const rows = within(members).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText("E001")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("擁有者")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("bob@example.com")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("成員")).toBeInTheDocument();

    const panel = screen.getByTestId("visibility-panel");
    expect(within(panel).getByRole("heading", { name: "誰看得到這個專案" })).toBeInTheDocument();
    expect(panel).toHaveTextContent("Auditor");
    expect(panel).toHaveTextContent("唯讀");
    expect(panel).toHaveTextContent("看不到");
  });

  it("有應用時顯示「應用」區塊：名稱、測試版本、測試環境狀態與開啟連結", async () => {
    renderDetail(newWorld({ application: makeApplication() }));
    const block = await screen.findByRole("region", { name: "應用" });
    expect(within(block).getByText("IT 需求單")).toBeInTheDocument();
    expect(within(block).getByText("v2")).toBeInTheDocument();
    expect(within(block).getByText("已部署")).toBeInTheDocument();
    expect(within(block).getByRole("link", { name: "應用資訊" })).toHaveAttribute("href", "/applications/a-1");
    expect(within(block).getByRole("link", { name: "開啟測試環境" })).toHaveAttribute("href", "/apps/it_request/test");
  });

  it("應用還沒有測試版本時顯示「—」", async () => {
    renderDetail(
      newWorld({
        application: makeApplication({
          test_version_id: null,
          test_version: null,
          test_environment_status: null,
          status: "draft",
        }),
      }),
    );
    const block = await screen.findByRole("region", { name: "應用" });
    expect(within(block).getAllByText("—")).toHaveLength(2);
    expect(within(block).getByRole("link", { name: "應用資訊" })).toHaveAttribute("href", "/applications/a-1");
    expect(within(block).queryByRole("link", { name: "開啟測試環境" })).not.toBeInTheDocument();
  });

  it("取不到應用（404）：不顯示「應用」區塊，其他內容照常", async () => {
    renderDetail(newWorld());
    await screen.findByRole("heading", { level: 1, name: "請假系統" });
    expect(screen.queryByRole("region", { name: "應用" })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "專案資訊" })).toBeInTheDocument();
  });

  it("有「開啟 AI 開發工作區」按鈕連到 /projects/{id}/workspace", async () => {
    renderDetail(newWorld());
    await screen.findByRole("heading", { level: 1, name: "請假系統" });
    expect(screen.getByRole("link", { name: "開啟 AI 開發工作區" })).toHaveAttribute("href", "/projects/p-1/workspace");
    expect(screen.getByRole("link", { name: "應用程式中心" })).toHaveAttribute("href", "/projects/p-1/application");
  });

  it("owner 不能被移除；其他成員有移除按鈕", async () => {
    renderDetail(newWorld());
    await screen.findByRole("heading", { level: 1, name: "請假系統" });
    expect(screen.queryByRole("button", { name: "移除 alice" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "移除 bob" })).toBeInTheDocument();
  });

  it("加入成員：用員工編號 POST，表格新增一列", async () => {
    const world = newWorld();
    renderDetail(world);
    await screen.findByRole("heading", { level: 1, name: "請假系統" });

    await userEvent.type(screen.getByLabelText("員工編號"), "E009");
    await userEvent.click(screen.getByRole("button", { name: "加入成員" }));

    expect(await screen.findByRole("status")).toHaveTextContent("已加入 carol");
    expect(world.calls.find((c) => c.method === "POST")).toMatchObject({
      path: "/api/v1/projects/p-1/members",
      body: { employee_no: "E009" },
    });
    const rows = within(screen.getByRole("region", { name: /專案成員/ })).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(screen.getByLabelText("員工編號")).toHaveValue("");
  });

  it("加入成員失敗：顯示後端訊息", async () => {
    const world = newWorld({ failNext: { status: 409, code: "CONFLICT", message: "這位使用者已經是專案成員" } });
    renderDetail(world);
    await screen.findByRole("heading", { level: 1, name: "請假系統" });
    await userEvent.type(screen.getByLabelText("員工編號"), "E002");
    await userEvent.click(screen.getByRole("button", { name: "加入成員" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("這位使用者已經是專案成員");
  });

  it("員工編號空白：不送出", async () => {
    const world = newWorld();
    renderDetail(world);
    await screen.findByRole("heading", { level: 1, name: "請假系統" });
    await userEvent.click(screen.getByRole("button", { name: "加入成員" }));
    expect(screen.getByRole("alert")).toHaveTextContent("請輸入要加入的員工編號");
    expect(world.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("移除成員：DELETE 後表格少一列", async () => {
    const world = newWorld();
    renderDetail(world);
    await screen.findByRole("heading", { level: 1, name: "請假系統" });
    await userEvent.click(screen.getByRole("button", { name: "移除 bob" }));

    expect(await screen.findByRole("status")).toHaveTextContent("已將 bob 移出專案");
    expect(world.calls.find((c) => c.method === "DELETE")?.path).toBe("/api/v1/projects/p-1/members/u-2");
    expect(within(screen.getByRole("region", { name: /專案成員/ })).getAllByRole("row").slice(1)).toHaveLength(1);
  });

  it("封存：頁面內二次確認，取消不送出，確認才 DELETE", async () => {
    const world = newWorld();
    renderDetail(world);
    await screen.findByRole("heading", { level: 1, name: "請假系統" });

    await userEvent.click(screen.getByRole("button", { name: "封存專案" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("確定要封存「請假系統」");
    expect(world.calls.some((c) => c.method === "DELETE")).toBe(false);

    await userEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(world.calls.some((c) => c.method === "DELETE")).toBe(false);

    await userEvent.click(screen.getByRole("button", { name: "封存專案" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確認封存" }));

    expect(await screen.findByRole("status")).toHaveTextContent("專案已封存");
    expect(world.calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
    expect(screen.getByRole("region", { name: "專案資訊" })).toHaveTextContent("已封存");
    // 封存後不能再編輯、封存、異動成員
    expect(screen.queryByRole("button", { name: "封存專案" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "編輯資訊" })).not.toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "加入成員" })).not.toBeInTheDocument();
    expect(screen.getByText("已封存的專案不能異動成員。")).toBeInTheDocument();
  });

  it("編輯資訊：PATCH 並更新標題", async () => {
    const world = newWorld();
    renderDetail(world);
    await screen.findByRole("heading", { level: 1, name: "請假系統" });

    await userEvent.click(screen.getByRole("button", { name: "編輯資訊" }));
    const name = screen.getByLabelText("專案名稱");
    await userEvent.clear(name);
    await userEvent.type(name, "新請假系統");
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));

    expect(await screen.findByRole("heading", { level: 1, name: "新請假系統" })).toBeInTheDocument();
    expect(world.calls.find((c) => c.method === "PATCH")?.body).toMatchObject({ name: "新請假系統" });
  });

  it("沒有寫入權限（成員、Auditor）：不顯示任何寫入控制", async () => {
    renderDetail(newWorld({ project: makeProject({ my_role: "member", can_write: false }) }));
    await screen.findByRole("heading", { level: 1, name: "請假系統" });
    expect(screen.queryByRole("button", { name: "封存專案" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "編輯資訊" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^移除/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "加入成員" })).not.toBeInTheDocument();
    expect(screen.getByText("只有專案擁有者與管理者可以異動成員。")).toBeInTheDocument();
  });

  it("404：說明可能不是成員，並提供回列表連結", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(errorBody("NOT_FOUND", "找不到這個專案"), 404)) as unknown as typeof fetch;
    render(<ProjectDetail projectId="p-1" clientOptions={clientOptions(fetchImpl)} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("找不到這個專案");
    expect(alert).toHaveTextContent("不是它的成員");
    expect(within(alert).getByRole("link", { name: "回到專案列表" })).toHaveAttribute("href", "/projects");
  });

  it("網路錯誤：顯示無法載入", async () => {
    const fetchImpl = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof fetch;
    render(<ProjectDetail projectId="p-1" clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("無法連線到後端");
  });
});
