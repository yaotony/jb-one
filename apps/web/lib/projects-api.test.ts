import { describe, expect, it, vi } from "vitest";

import { clientOptions, errorBody, listBody, makeProject, ok } from "@/test/project-fixtures";
import { clearSession } from "@/lib/auth/session";
import { jsonResponse } from "@/test/helpers";
import {
  addMember,
  archiveProject,
  createProject,
  describeFailure,
  getDashboardSummary,
  listMembers,
  listProjects,
  removeMember,
  updateProject,
} from "./projects-api";

function stub(body: unknown, status = 200) {
  return vi.fn(async () => jsonResponse(body, status)) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
}

function lastCall(fetchImpl: ReturnType<typeof stub>) {
  const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
  return { url, init, headers: init.headers as Record<string, string> };
}

describe("projects-api", () => {
  it("listProjects：帶 Bearer token、狀態、分頁參數", async () => {
    const fetchImpl = stub(listBody([makeProject()]));
    const result = await listProjects({ status: "archived", page: 2, pageSize: 10 }, clientOptions(fetchImpl));
    const { url, headers } = lastCall(fetchImpl);
    expect(url).toBe("http://api.test/api/v1/projects?status=archived&page=2&page_size=10");
    expect(headers.Authorization).toBe("Bearer test-token");
    expect(result.ok && result.meta.total).toBe(1);
  });

  it("沒有 token 就不送 Authorization", async () => {
    const fetchImpl = stub(listBody([]));
    clearSession();
    await listProjects({}, { baseUrl: "http://api.test", fetchImpl, onSessionExpired: () => {} });
    expect(lastCall(fetchImpl).headers.Authorization).toBeUndefined();
    expect(lastCall(fetchImpl).url).toBe("http://api.test/api/v1/projects?page=1&page_size=20");
  });

  it("includeArchived 轉成 include_archived=true", async () => {
    const fetchImpl = stub(listBody([]));
    await listProjects({ includeArchived: true }, clientOptions(fetchImpl));
    expect(lastCall(fetchImpl).url).toContain("include_archived=true");
  });

  it("寫入端點的方法、路徑與 JSON body", async () => {
    type Case = { call: (f: typeof fetch) => Promise<unknown>; method: string; path: string; body?: unknown };
    const cases: Case[] = [
      { call: (f) => createProject({ name: "A" }, clientOptions(f)), method: "POST", path: "/api/v1/projects", body: { name: "A" } },
      { call: (f) => updateProject("p 1", { name: "B" }, clientOptions(f)), method: "PATCH", path: "/api/v1/projects/p%201", body: { name: "B" } },
      { call: (f) => archiveProject("p1", clientOptions(f)), method: "DELETE", path: "/api/v1/projects/p1" },
      { call: (f) => listMembers("p1", clientOptions(f)), method: "GET", path: "/api/v1/projects/p1/members" },
      { call: (f) => addMember("p1", { employee_no: "E9" }, clientOptions(f)), method: "POST", path: "/api/v1/projects/p1/members", body: { employee_no: "E9" } },
      { call: (f) => removeMember("p1", "u9", clientOptions(f)), method: "DELETE", path: "/api/v1/projects/p1/members/u9" },
      { call: (f) => getDashboardSummary(clientOptions(f)), method: "GET", path: "/api/v1/dashboard/summary" },
    ];
    for (const { call, method, path, body } of cases) {
      const fetchImpl = stub(ok({}));
      await call(fetchImpl);
      const { url, init, headers } = lastCall(fetchImpl);
      expect(url).toBe(`http://api.test${path}`);
      expect(init.method ?? "GET").toBe(method);
      expect(headers.Authorization).toBe("Bearer test-token");
      if (body !== undefined) {
        expect(JSON.parse(init.body as string)).toEqual(body);
        expect(headers["Content-Type"]).toBe("application/json");
      }
    }
  });

  it("401：refresh 一次再重試（authFetch）", async () => {
    const calls: string[] = [];
    const fetchImpl = vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input)).pathname;
      calls.push(path);
      if (path === "/api/v1/auth/refresh") return jsonResponse(ok({ access_token: "fresh", token_type: "bearer", expires_in: 900 }));
      return calls.filter((p) => p === "/api/v1/projects").length === 1
        ? jsonResponse(errorBody("UNAUTHORIZED", "請先登入"), 401)
        : jsonResponse(listBody([makeProject()]));
    }) as unknown as typeof fetch;
    const result = await listProjects({}, clientOptions(fetchImpl));
    expect(result.ok).toBe(true);
    expect(calls).toEqual(["/api/v1/projects", "/api/v1/auth/refresh", "/api/v1/projects"]);
  });

  it("describeFailure：401、403、404、網路錯誤", async () => {
    const make = async (status: number, code: string, message: string) => {
      const result = await getDashboardSummary(clientOptions(stub(errorBody(code, message), status)));
      if (result.ok) throw new Error("應該失敗");
      return describeFailure(result);
    };
    expect(await make(401, "UNAUTHORIZED", "請先登入")).toContain("重新登入");
    expect(await make(403, "FORBIDDEN", "沒有執行此操作的權限")).toContain("沒有權限");
    expect(await make(404, "NOT_FOUND", "找不到這個專案")).toBe("找不到這個專案");

    const network = await getDashboardSummary({
      baseUrl: "http://api.test",
      onSessionExpired: () => {},
      fetchImpl: vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }) as unknown as typeof fetch,
    });
    if (network.ok) throw new Error("應該失敗");
    expect(describeFailure(network)).toContain("無法連線到後端");
  });
});
