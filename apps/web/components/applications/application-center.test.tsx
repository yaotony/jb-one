import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { makeApplication, makeService } from "@/test/code-service-fixtures";
import { jsonResponse } from "@/test/helpers";
import { clientOptions, errorBody, ok } from "@/test/project-fixtures";
import { ApplicationCenter } from "./application-center";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/application" }));

describe("ApplicationCenter", () => {
  it("顯示標題、分頁導覽與程式碼服務", async () => {
    const fetchImpl = vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input)).pathname;
      if (path === "/api/v1/projects/p-1/application") return jsonResponse(ok(makeApplication()));
      if (path === "/api/v1/applications/a-1/services") return jsonResponse(ok([makeService()]));
      return jsonResponse(errorBody("NOT_FOUND", "找不到"), 404);
    }) as unknown as typeof fetch;
    render(<ApplicationCenter projectId="p-1" clientOptions={clientOptions(fetchImpl)} />);

    expect(screen.getByRole("heading", { level: 1, name: "應用程式中心" })).toBeInTheDocument();
    const nav = await screen.findByRole("navigation", { name: "應用程式中心分頁" });
    expect(nav).toHaveTextContent("程式碼服務");
    expect(nav.querySelector('[aria-current="page"]')).toHaveTextContent("程式碼服務");
    expect(await screen.findByRole("button", { name: "leave_api" })).toBeInTheDocument();
  });

  it("application 404 顯示「找不到這個應用」", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(errorBody("NOT_FOUND", "找不到請求的資源"), 404)) as unknown as typeof fetch;
    render(<ApplicationCenter projectId="p-1" clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到這個應用");
    expect(screen.getByRole("heading", { level: 1, name: "應用程式中心" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "應用程式中心分頁" })).not.toBeInTheDocument();
  });
});
