import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, ok } from "@/test/project-fixtures";
import {
  commentPullRequest,
  getBuild,
  getBuildDiff,
  getBuildLog,
  getProjectApplication,
  getService,
  listBuilds,
  listServices,
  retryBuild,
  triggerBuild,
} from "./code-services-api";

function stub(body: unknown, status = 200) {
  return vi.fn(async () => jsonResponse(body, status)) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
}

describe("code-services-api", () => {
  it("各端點的方法、路徑與 JSON body", async () => {
    type Case = { call: (f: typeof fetch) => Promise<unknown>; method: string; path: string; body?: unknown };
    const cases: Case[] = [
      { call: (f) => getProjectApplication("p 1", clientOptions(f)), method: "GET", path: "/api/v1/projects/p%201/application" },
      { call: (f) => listServices("a1", clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/services" },
      { call: (f) => getService("s1", clientOptions(f)), method: "GET", path: "/api/v1/services/s1" },
      { call: (f) => listBuilds("s1", { page: 2, pageSize: 5 }, clientOptions(f)), method: "GET", path: "/api/v1/services/s1/builds?page=2&page_size=5" },
      { call: (f) => listBuilds("s1", {}, clientOptions(f)), method: "GET", path: "/api/v1/services/s1/builds?page=1&page_size=20" },
      { call: (f) => triggerBuild("s1", { branch: "feature/report" }, clientOptions(f)), method: "POST", path: "/api/v1/services/s1/builds", body: { branch: "feature/report" } },
      { call: (f) => getBuild("b1", clientOptions(f)), method: "GET", path: "/api/v1/builds/b1" },
      { call: (f) => getBuildLog("b1", clientOptions(f)), method: "GET", path: "/api/v1/builds/b1/log" },
      { call: (f) => getBuildDiff("b1", clientOptions(f)), method: "GET", path: "/api/v1/builds/b1/diff" },
      { call: (f) => commentPullRequest("s1", 7, "請改用分頁", clientOptions(f)), method: "POST", path: "/api/v1/services/s1/pull-requests/7/comments", body: { body: "請改用分頁" } },
      { call: (f) => retryBuild("b1", clientOptions(f)), method: "POST", path: "/api/v1/builds/b1/retry" },
    ];
    for (const { call, method, path, body } of cases) {
      const fetchImpl = stub(ok({}));
      await call(fetchImpl);
      const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
      const headers = init.headers as Record<string, string>;
      expect(url).toBe(`http://api.test${path}`);
      expect(init.method ?? "GET").toBe(method);
      expect(headers.Authorization).toBe("Bearer test-token");
      if (body !== undefined) {
        expect(JSON.parse(init.body as string)).toEqual(body);
        expect(headers["Content-Type"]).toBe("application/json");
      } else {
        expect(init.body).toBeUndefined();
      }
    }
  });
});
