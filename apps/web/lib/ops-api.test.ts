import { describe, expect, it, vi } from "vitest";

import { fakeEventSources } from "@/test/event-source";
import { jsonResponse } from "@/test/helpers";
import { streamEvent } from "@/test/ops-fixtures";
import {
  diagnoseIncident,
  executeIncidentAction,
  getOpsSettings,
  incidentEventsUrl,
  listIncidentActions,
  listIncidents,
  subscribeIncidentEvents,
  updateOpsSettings,
} from "./ops-api";

function ticketBackend() {
  let seq = 0;
  const calls: string[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL) => {
    calls.push(new URL(String(input)).pathname);
    seq += 1;
    return jsonResponse({ success: true, data: { ticket: `tk-${seq}`, expires_in: 60 }, meta: {} });
  }) as unknown as typeof fetch;
  return { calls, fetchImpl };
}

describe("subscribeIncidentEvents", () => {
  it("用 /ops/events/ticket 換 ticket；斷線時換新 ticket、帶 last_event_id 重連；重複 id 不再交給呼叫端", async () => {
    const backend = ticketBackend();
    const sources = fakeEventSources();
    const received: number[] = [];
    const stop = subscribeIncidentEvents((event) => received.push(event.id), {
      baseUrl: "http://api.test",
      fetchImpl: backend.fetchImpl,
      eventSource: sources.factory,
      retryDelayMs: 0,
    });
    await vi.waitFor(() => expect(sources.instances).toHaveLength(1));
    const first = sources.latest()!;
    expect(first.url).toBe("http://api.test/api/v1/ops/incidents/events?ticket=tk-1");

    const event = streamEvent({ id: 77 });
    first.emit(event);
    first.emit(event);
    expect(received).toEqual([77]);

    first.fail();
    expect(first.closed).toBe(true);
    await vi.waitFor(() => expect(sources.instances).toHaveLength(2));
    expect(sources.latest()!.url).toBe("http://api.test/api/v1/ops/incidents/events?ticket=tk-2&last_event_id=77");
    expect(backend.calls).toEqual(["/api/v1/ops/events/ticket", "/api/v1/ops/events/ticket"]);

    stop();
    expect(sources.latest()!.closed).toBe(true);
  });

  it("ticket 換不到就退避重試；取消訂閱後不再連線", async () => {
    vi.useFakeTimers();
    try {
      let allow = false;
      const fetchImpl = vi.fn(async () =>
        allow
          ? jsonResponse({ success: true, data: { ticket: "tk", expires_in: 60 }, meta: {} })
          : jsonResponse({ success: false, error: { code: "FORBIDDEN", message: "沒有權限", details: [] } }, 403),
      ) as unknown as typeof fetch;
      const sources = fakeEventSources();
      const stop = subscribeIncidentEvents(() => {}, {
        baseUrl: "http://api.test",
        fetchImpl,
        eventSource: sources.factory,
        retryDelayMs: 100,
      });
      await vi.advanceTimersByTimeAsync(0);
      expect(sources.instances).toHaveLength(0);
      allow = true;
      await vi.advanceTimersByTimeAsync(100);
      expect(sources.instances).toHaveLength(1);
      stop();
      sources.latest()!.fail();
      await vi.advanceTimersByTimeAsync(1000);
      expect(sources.instances).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("沒有 EventSource（SSR、測試環境）：不連線也不打 API", () => {
    const fetchImpl = vi.fn() as unknown as typeof fetch;
    const stop = subscribeIncidentEvents(() => {}, { fetchImpl });
    expect(fetchImpl).not.toHaveBeenCalled();
    stop();
  });

  it("incidentEventsUrl 可指定單一異常", () => {
    expect(incidentEventsUrl("t", null, "inc-1", "http://a.test/")).toBe(
      "http://a.test/api/v1/ops/incidents/events?ticket=t&incident_id=inc-1",
    );
  });
});

describe("listIncidents", () => {
  it("組查詢字串並把 meta 轉成分頁資訊", async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse({ success: true, data: [], meta: { page: 2, page_size: 20, total: 41 } }),
    ) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
    const result = await listIncidents(
      { page: 2, severity: "critical", status: "open", service: "api", applicationId: "a-1", from: "2026-12-01T00:00:00Z" },
      { baseUrl: "http://api.test", fetchImpl },
    );
    expect(result.ok && result.data.meta).toEqual({ page: 2, page_size: 20, total: 41 });
    const url = new URL(String((fetchImpl.mock.calls[0] as unknown[])[0]));
    expect(Object.fromEntries(url.searchParams)).toEqual({
      page: "2",
      page_size: "20",
      severity: "critical",
      status: "open",
      service: "api",
      application_id: "a-1",
      from: "2026-12-01T00:00:00Z",
    });
  });
});

describe("A12 維運 API", () => {
  function capture(data: unknown, status = 200) {
    const calls: { path: string; method: string; body: string | null }[] = [];
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({
        path: new URL(String(input)).pathname,
        method: (init?.method ?? "GET").toUpperCase(),
        body: typeof init?.body === "string" ? init.body : null,
      });
      return jsonResponse({ success: true, data, meta: {} }, status);
    }) as unknown as typeof fetch;
    return { calls, options: { baseUrl: "http://api.test", fetchImpl } };
  }

  it("diagnoseIncident：POST /diagnose，body 帶 note", async () => {
    const { calls, options } = capture({ task_id: "t-1", incident: {} }, 202);
    const result = await diagnoseIncident("inc 1", { note: "剛部署" }, options);
    expect(result.ok).toBe(true);
    expect(calls[0]).toEqual({ path: "/api/v1/ops/incidents/inc%201/diagnose", method: "POST", body: '{"note":"剛部署"}' });
  });

  it("executeIncidentAction：POST /actions，帶 action_code、target、note", async () => {
    const { calls, options } = capture({ action: {}, incident: {} });
    await executeIncidentAction("inc-1", { action_code: "rerun_task", target: "t-9", note: null }, options);
    expect(calls[0]!.path).toBe("/api/v1/ops/incidents/inc-1/actions");
    expect(calls[0]!.method).toBe("POST");
    expect(JSON.parse(calls[0]!.body!)).toEqual({ action_code: "rerun_task", target: "t-9", note: null });
  });

  it("listIncidentActions：GET /actions", async () => {
    const { calls, options } = capture([]);
    const result = await listIncidentActions("inc-1", options);
    expect(result.ok && result.data).toEqual([]);
    expect(calls[0]).toEqual({ path: "/api/v1/ops/incidents/inc-1/actions", method: "GET", body: null });
  });

  it("getOpsSettings／updateOpsSettings：GET 與 PUT /ops/settings", async () => {
    const { calls, options } = capture({ auto_remediation_enabled: true });
    await getOpsSettings(options);
    await updateOpsSettings({ hourly_limit_default: 5, actions: { rerun_task: { enabled: false, hourly_limit: null } } }, options);
    expect(calls[0]).toEqual({ path: "/api/v1/ops/settings", method: "GET", body: null });
    expect(calls[1]!.method).toBe("PUT");
    expect(JSON.parse(calls[1]!.body!)).toEqual({
      hourly_limit_default: 5,
      actions: { rerun_task: { enabled: false, hourly_limit: null } },
    });
  });
});
