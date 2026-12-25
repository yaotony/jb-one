import type { ApiError, ApiSuccess, ReadyStatus } from "@jb-one/shared-types";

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
