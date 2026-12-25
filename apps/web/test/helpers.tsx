import type { ApiError, ApiSuccess, MeData, ReadyStatus } from "@jb-one/shared-types";

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export const readyOk: ApiSuccess<ReadyStatus> = {
  success: true,
  data: {
    status: "ready",
    checks: [
      { name: "database", status: "ok", latency_ms: 3.2, error: null },
      { name: "redis", status: "ok", latency_ms: 1.1, error: null },
    ],
  },
  meta: {},
};

export const readyUnavailable: ApiError = {
  success: false,
  error: {
    code: "SERVICE_UNAVAILABLE",
    message: "依賴服務不可用：redis",
    details: [
      { name: "database", status: "ok", latency_ms: 2.5, error: null },
      { name: "redis", status: "error", latency_ms: null, error: "timeout" },
    ],
  },
};

export function apiOk<T>(data: T): ApiSuccess<T> {
  return { success: true, data, meta: {} };
}

export function apiFail(code: string, message: string): ApiError {
  return { success: false, error: { code, message, details: [] } };
}

export const meFixture: MeData = {
  id: "11111111-1111-1111-1111-111111111111",
  employee_no: "E001",
  username: "王小明",
  email: "ming@example.com",
  status: "active",
  password_login_enabled: true,
  sso_bound: false,
  department: { id: "22222222-2222-2222-2222-222222222222", code: "IT", name: "資訊中心" },
  roles: [{ code: "system_admin", name: "系統管理員" }],
  permissions: ["system.health.read"],
};
