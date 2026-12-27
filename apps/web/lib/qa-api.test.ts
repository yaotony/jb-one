import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, ok } from "@/test/project-fixtures";
import {
  cancelQaRun,
  createQaRun,
  getQaRun,
  getQaRunLog,
  listApplicationQaRuns,
  listQaRuns,
  listQaTestCases,
  passRatesFromMeta,
} from "./qa-api";

function stub(body: unknown, status = 200) {
  return vi.fn(async () => jsonResponse(body, status)) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
}

describe("qa-api", () => {
  it("各端點的方法、路徑與 JSON body", async () => {
    type Case = { call: (f: typeof fetch) => Promise<unknown>; method: string; path: string; body?: unknown };
    const cases: Case[] = [
      { call: (f) => createQaRun("a 1", {}, clientOptions(f)), method: "POST", path: "/api/v1/applications/a%201/qa/runs", body: {} },
      { call: (f) => createQaRun("a1", { version_id: "v-2" }, clientOptions(f)), method: "POST", path: "/api/v1/applications/a1/qa/runs", body: { version_id: "v-2" } },
      { call: (f) => cancelQaRun("q1", clientOptions(f)), method: "POST", path: "/api/v1/qa/runs/q1/cancel" },
      { call: (f) => listApplicationQaRuns("a1", { page: 2, pageSize: 5 }, clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/qa/runs?page=2&page_size=5" },
      { call: (f) => listApplicationQaRuns("a1", {}, clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/qa/runs?page=1&page_size=20" },
      { call: (f) => getQaRun("q1", clientOptions(f)), method: "GET", path: "/api/v1/qa/runs/q1" },
      { call: (f) => getQaRunLog("q1", clientOptions(f)), method: "GET", path: "/api/v1/qa/runs/q1/logs" },
      { call: (f) => listQaTestCases("a1", undefined, clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/test-cases" },
      { call: (f) => listQaTestCases("a1", "v 2", clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/test-cases?version_id=v%202" },
      { call: (f) => listQaRuns({}, clientOptions(f)), method: "GET", path: "/api/v1/qa/runs?page=1&page_size=20" },
      {
        call: (f) => listQaRuns({ applicationId: "a1", status: "failed", page: 3, pageSize: 10 }, clientOptions(f)),
        method: "GET",
        path: "/api/v1/qa/runs?application_id=a1&status=failed&page=3&page_size=10",
      },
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

  it("passRatesFromMeta：取出 meta.pass_rates，格式不符回空陣列", () => {
    expect(passRatesFromMeta({ pass_rates: [{ total: 1 }] })).toEqual([{ total: 1 }]);
    expect(passRatesFromMeta({})).toEqual([]);
    expect(passRatesFromMeta({ pass_rates: "x" })).toEqual([]);
  });
});
