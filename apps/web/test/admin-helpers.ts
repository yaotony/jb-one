import type {
  ApiError,
  DepartmentItem,
  PermissionItem,
  RoleItem,
  UserItem,
} from "@jb-one/shared-types";
import { vi } from "vitest";

import { jsonResponse } from "./helpers";

export type Handler = (request: { url: URL; method: string; body: string | null }) => Response;

/** 依「METHOD /path」分派的 fetch mock；沒有對應的請求會讓測試失敗。 */
export function mockApi(routes: Record<string, Handler>) {
  const calls: { key: string; url: URL; method: string; body: string | null }[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input));
    const method = (init?.method ?? "GET").toUpperCase();
    const body = typeof init?.body === "string" ? init.body : null;
    const key = `${method} ${url.pathname}`;
    calls.push({ key, url, method, body });
    const handler = routes[key];
    if (!handler) throw new Error(`未預期的請求：${key}`);
    return handler({ url, method, body });
  });
  vi.stubGlobal("fetch", fn);
  return { calls, fn };
}

export function ok(data: unknown, meta: Record<string, unknown> = {}, status = 200): Response {
  return jsonResponse({ success: true, data, meta }, status);
}

export function fail(status: number, code: string, message: string, details: unknown[] = []): Response {
  const body: ApiError = { success: false, error: { code, message, details } };
  return jsonResponse(body, status);
}

export const department = (over: Partial<DepartmentItem> = {}): DepartmentItem => ({
  id: "d-root",
  code: "hq",
  name: "總公司",
  parent_id: null,
  depth: 0,
  user_count: 3,
  child_count: 1,
  manager: null,
  ...over,
});

export const departments: DepartmentItem[] = [
  department(),
  department({ id: "d-it", code: "it", name: "資訊部", parent_id: "d-root", depth: 1, user_count: 12, child_count: 0 }),
];

export const user = (over: Partial<UserItem> = {}): UserItem => ({
  id: "u-1",
  employee_no: "E0001",
  username: "王小明",
  email: "ming@example.com",
  status: "active",
  password_login_enabled: true,
  sso_bound: false,
  department: { id: "d-it", code: "it", name: "資訊部" },
  roles: [{ code: "developer", name: "Developer" }],
  last_login_at: null,
  created_at: "2026-12-01T00:00:00Z",
  ...over,
});

export const role = (over: Partial<RoleItem> = {}): RoleItem => ({
  id: "r-1",
  code: "general_user",
  name: "General User",
  builtin: true,
  permissions: ["projects.read"],
  user_count: 5,
  ...over,
});

export const permissions: PermissionItem[] = [
  { code: "projects.read", description: "檢視專案" },
  { code: "projects.create", description: "建立專案" },
  { code: "users.read", description: "檢視使用者" },
];
