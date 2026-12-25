import { setAccessToken } from "@/lib/auth/session";
import type { ApiSuccess, DashboardSummary, Project, ProjectMember } from "@jb-one/shared-types";

export function makeProject(overrides: Partial<Project> = {}): Project {
  return {
    id: "p-1",
    name: "請假系統",
    description: "人資部的請假申請與簽核",
    status: "active",
    department: { id: "d-1", code: "hr", name: "人資部" },
    owner: { id: "u-1", employee_no: "E001", username: "alice" },
    member_count: 2,
    my_role: "owner",
    can_write: true,
    created_at: "2026-12-20T03:00:00Z",
    updated_at: "2026-12-21T03:00:00Z",
    ...overrides,
  };
}

export function makeMember(overrides: Partial<ProjectMember> = {}): ProjectMember {
  return {
    user_id: "u-1",
    employee_no: "E001",
    username: "alice",
    email: "alice@example.com",
    role: "owner",
    created_at: "2026-12-20T03:00:00Z",
    ...overrides,
  };
}

export function listBody(
  items: Project[],
  meta: { page?: number; page_size?: number; total?: number } = {},
): ApiSuccess<Project[]> {
  return {
    success: true,
    data: items,
    meta: { page: 1, page_size: 20, total: items.length, ...meta },
  };
}

export function ok<T>(data: T): ApiSuccess<T> {
  return { success: true, data, meta: {} };
}

export const summaryUser: DashboardSummary = { projects_count: 3 };
export const summaryAdmin: DashboardSummary = { projects_count: 12, users_count: 48 };
export const errorBody = (code: string, message: string) => ({
  success: false,
  error: { code, message, details: [] },
});

/**
 * 測試用 client 設定：固定 baseUrl，並把 access token 設成 "test-token"（authFetch 從 session 取）。
 * `onSessionExpired` 換成 no-op，401 後 refresh 失敗時不會真的導頁。
 */
export const clientOptions = (fetchImpl: typeof fetch) => {
  setAccessToken("test-token");
  return { baseUrl: "http://api.test", fetchImpl, onSessionExpired: () => {} };
};
