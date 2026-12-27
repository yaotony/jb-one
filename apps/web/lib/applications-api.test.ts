import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, ok } from "@/test/project-fixtures";
import {
  compareVersions,
  getAppSecrets,
  getAppVersion,
  getApplication,
  getProjectApplication,
  getRoleAssignments,
  listAppVersions,
  listApplications,
  listDeployments,
  replaceRoleAssignments,
  rollbackTestEnvironment,
  updateAppSecrets,
  updateApplication,
} from "./applications-api";

function stub() {
  return vi.fn(async () => jsonResponse(ok([]))) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
}

function lastCall(fetchImpl: ReturnType<typeof stub>) {
  const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
  return { url, init, headers: init.headers as Record<string, string> };
}

describe("applications-api", () => {
  it("listApplications：預設只帶分頁；mine 只有 true 才帶", async () => {
    const a = stub();
    await listApplications({}, clientOptions(a));
    expect(lastCall(a).url).toBe("http://api.test/api/v1/applications?page=1&page_size=20");
    expect(lastCall(a).headers.Authorization).toBe("Bearer test-token");

    const b = stub();
    await listApplications({ mine: false }, clientOptions(b));
    expect(lastCall(b).url).not.toContain("mine");

    const c = stub();
    await listApplications(
      { page: 2, pageSize: 10, q: " 請假 ", departmentId: "d-1", status: "testing", mine: true },
      clientOptions(c),
    );
    const url = new URL(lastCall(c).url);
    expect(Object.fromEntries(url.searchParams)).toEqual({
      page: "2",
      page_size: "10",
      q: "請假",
      department_id: "d-1",
      status: "testing",
      mine: "true",
    });
  });

  it("各端點的方法、路徑與 JSON body", async () => {
    type Case = { call: (f: typeof fetch) => Promise<unknown>; method: string; path: string; body?: unknown };
    const cases: Case[] = [
      { call: (f) => getApplication("a 1", clientOptions(f)), method: "GET", path: "/api/v1/applications/a%201" },
      { call: (f) => getProjectApplication("p1", clientOptions(f)), method: "GET", path: "/api/v1/projects/p1/application" },
      {
        call: (f) => updateApplication("a1", { name: "新名稱", owner_employee_no: "E9" }, clientOptions(f)),
        method: "PATCH",
        path: "/api/v1/applications/a1",
        body: { name: "新名稱", owner_employee_no: "E9" },
      },
      { call: (f) => listAppVersions("a1", undefined, clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/versions" },
      { call: (f) => listAppVersions("a1", 2, clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/versions?page=2" },
      { call: (f) => getAppVersion("v1", clientOptions(f)), method: "GET", path: "/api/v1/app-versions/v1" },
      { call: (f) => listDeployments("a1", 3, clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/deployments?page=3" },
      { call: (f) => getRoleAssignments("a1", clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/role-assignments" },
      {
        call: (f) =>
          replaceRoleAssignments("a1", { assignments: [{ role_code: "applicant", employee_no: "E1" }] }, clientOptions(f)),
        method: "PUT",
        path: "/api/v1/applications/a1/role-assignments",
        body: { assignments: [{ role_code: "applicant", employee_no: "E1" }] },
      },
      {
        call: (f) => rollbackTestEnvironment("a1", { app_version_id: "v1" }, clientOptions(f)),
        method: "POST",
        path: "/api/v1/applications/a1/environments/test/rollback",
        body: { app_version_id: "v1" },
      },
      {
        call: (f) => compareVersions("a1", "v1", "v2", clientOptions(f)),
        method: "GET",
        path: "/api/v1/applications/a1/versions/compare?from=v1&to=v2",
      },
      { call: (f) => getAppSecrets("a1", "test", clientOptions(f)), method: "GET", path: "/api/v1/applications/a1/secrets?environment=test" },
      {
        call: (f) => updateAppSecrets("a1", "production", { secrets: { SMTP_PASSWORD: "x", OLD: null } }, clientOptions(f)),
        method: "PUT",
        path: "/api/v1/applications/a1/secrets?environment=production",
        body: { secrets: { SMTP_PASSWORD: "x", OLD: null } },
      },
    ];
    for (const { call, method, path, body } of cases) {
      const fetchImpl = stub();
      await call(fetchImpl);
      const { url, init, headers } = lastCall(fetchImpl);
      expect(url).toBe(`http://api.test${path}`);
      expect(init.method ?? "GET").toBe(method);
      if (body !== undefined) {
        expect(JSON.parse(init.body as string)).toEqual(body);
        expect(headers["Content-Type"]).toBe("application/json");
      }
    }
  });
});
