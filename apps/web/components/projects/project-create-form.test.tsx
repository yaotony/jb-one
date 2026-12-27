import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, errorBody, makeProject, ok } from "@/test/project-fixtures";
import { ProjectCreateForm } from "./project-create-form";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
const navigate = vi.fn();
vi.mock("@/lib/navigate", () => ({ navigateFullPage: (path: string) => navigate(path) }));

const asFetch = (fn: unknown) => fn as typeof fetch & ReturnType<typeof vi.fn>;

describe("ProjectCreateForm", () => {
  beforeEach(() => {
    push.mockClear();
    navigate.mockClear();
  });

  it("渲染欄位與說明", () => {
    render(<ProjectCreateForm clientOptions={clientOptions(asFetch(vi.fn()))} />);
    expect(screen.getByRole("form", { name: "建立專案" })).toBeInTheDocument();
    expect(screen.getByLabelText("專案名稱")).toBeInTheDocument();
    expect(screen.getByLabelText("說明（選填）")).toBeInTheDocument();
    expect(screen.getByText(/所屬部門預設為你的部門/)).toBeInTheDocument();
  });

  it("名稱空白：顯示錯誤、不送出", async () => {
    const fetchImpl = asFetch(vi.fn());
    render(<ProjectCreateForm clientOptions={clientOptions(fetchImpl)} />);
    await userEvent.type(screen.getByLabelText("專案名稱"), "   ");
    await userEvent.click(screen.getByRole("button", { name: "建立專案" }));
    expect(screen.getByText("請輸入專案名稱。")).toBeInTheDocument();
    expect(screen.getByLabelText("專案名稱")).toHaveAttribute("aria-invalid", "true");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("送出：POST 成功後整頁導向明細頁（不停在「建立中…」，#162）", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(ok(makeProject({ id: "new-1" })), 201)));
    render(<ProjectCreateForm clientOptions={clientOptions(fetchImpl)} />);
    await userEvent.type(screen.getByLabelText("專案名稱"), "  採購系統 ");
    await userEvent.type(screen.getByLabelText("說明（選填）"), "採購申請");
    await userEvent.click(screen.getByRole("button", { name: "建立專案" }));

    await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith("/projects/new-1"));
    expect(push).not.toHaveBeenCalled();
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test/api/v1/projects");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ name: "採購系統", description: "採購申請" });
  });

  it("後端拒絕：顯示錯誤並可再送出", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(errorBody("FORBIDDEN", "不能在其他部門建立專案"), 403)));
    render(<ProjectCreateForm clientOptions={clientOptions(fetchImpl)} />);
    await userEvent.type(screen.getByLabelText("專案名稱"), "X");
    await userEvent.click(screen.getByRole("button", { name: "建立專案" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("不能在其他部門建立專案");
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "建立專案" })).toBeEnabled();
  });

  it("取消回到列表", async () => {
    render(<ProjectCreateForm clientOptions={clientOptions(asFetch(vi.fn()))} />);
    await userEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(push).toHaveBeenCalledWith("/projects");
  });
});
