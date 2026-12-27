import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, ok } from "@/test/project-fixtures";
import {
  createSecurityException,
  getSecuritySettings,
  listBuildFindings,
  listSecurityExceptions,
  listSecurityFindings,
  listSecurityScans,
  revokeSecurityException,
  updateSecuritySettings,
} from "./security-api";

function stub(body: unknown, status = 200) {
  return vi.fn(async () => jsonResponse(body, status)) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
}

describe("security-api", () => {
  it("各端點的方法、路徑與 JSON body", async () => {
    type Case = { call: (f: typeof fetch) => Promise<unknown>; method: string; path: string; body?: unknown };
    const create = {
      application_id: "a1",
      tool: "semgrep" as const,
      rule_id: "python.sql",
      package: null,
      reason: "誤報",
      expires_at: "2027-01-20T00:00:00.000Z",
    };
    const cases: Case[] = [
      { call: (f) => listBuildFindings("b 1", clientOptions(f)), method: "GET", path: "/api/v1/builds/b%201/findings" },
      {
        call: (f) =>
          listSecurityFindings(
            { applicationId: "a1", severity: "high", tool: "trivy_image", page: 2, pageSize: 10 },
            clientOptions(f),
          ),
        method: "GET",
        path: "/api/v1/security/findings?application_id=a1&severity=high&tool=trivy_image&page=2&page_size=10",
      },
      { call: (f) => listSecurityFindings({}, clientOptions(f)), method: "GET", path: "/api/v1/security/findings?page=1&page_size=50" },
      { call: (f) => getSecuritySettings(clientOptions(f)), method: "GET", path: "/api/v1/security/settings" },
      {
        call: (f) => updateSecuritySettings({ severity_threshold: "medium" }, clientOptions(f)),
        method: "PUT",
        path: "/api/v1/security/settings",
        body: { severity_threshold: "medium" },
      },
      { call: (f) => listSecurityExceptions(undefined, clientOptions(f)), method: "GET", path: "/api/v1/security/exceptions" },
      { call: (f) => listSecurityExceptions("a1", clientOptions(f)), method: "GET", path: "/api/v1/security/exceptions?application_id=a1" },
      { call: (f) => createSecurityException(create, clientOptions(f)), method: "POST", path: "/api/v1/security/exceptions", body: create },
      { call: (f) => revokeSecurityException("e1", clientOptions(f)), method: "DELETE", path: "/api/v1/security/exceptions/e1" },
      { call: (f) => listSecurityScans(clientOptions(f)), method: "GET", path: "/api/v1/security/scans" },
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
