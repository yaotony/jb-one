import { describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { jsonResponse } from "@/test/helpers";
import { subscribeProjectEvents } from "./tasks-api";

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

describe("subscribeProjectEvents", () => {
  it("用一次性 ticket 連線；出錯時關掉、換新 ticket 並帶 last_event_id 重連", async () => {
    const backend = ticketBackend();
    const sources = fakeEventSources();
    const received: number[] = [];
    const stop = subscribeProjectEvents("p-1", (event) => received.push(event.id), {
      baseUrl: "http://api.test",
      fetchImpl: backend.fetchImpl,
      eventSource: sources.factory,
      retryDelayMs: 0,
    });
    await vi.waitFor(() => expect(sources.instances).toHaveLength(1));
    const first = sources.latest()!;
    expect(first.url).toBe("http://api.test/api/v1/projects/p-1/events?ticket=tk-1");

    const a = sse("task.status", { task_id: "t", parent_task_id: null, conversation_id: "c", stage: null, status: "running", error: null });
    first.emit(a);
    first.emit(a); // 重複的 id 不再交給呼叫端
    expect(received).toEqual([a.id]);

    first.fail();
    expect(first.closed).toBe(true);
    await vi.waitFor(() => expect(sources.instances).toHaveLength(2));
    expect(sources.latest()!.url).toBe(`http://api.test/api/v1/projects/p-1/events?ticket=tk-2&last_event_id=${a.id}`);
    expect(backend.calls).toEqual(["/api/v1/ai/events/ticket", "/api/v1/ai/events/ticket"]);

    stop();
    expect(sources.latest()!.closed).toBe(true);
  });

  it("連續斷線時指數退避（加倍、有上限），連上後重設；每次都帶最後的 event id", async () => {
    vi.useFakeTimers();
    try {
      const backend = ticketBackend();
      const sources = fakeEventSources();
      const stop = subscribeProjectEvents("p-1", () => {}, {
        baseUrl: "http://api.test",
        fetchImpl: backend.fetchImpl,
        eventSource: sources.factory,
        retryDelayMs: 100,
        maxRetryDelayMs: 400,
      });
      await vi.advanceTimersByTimeAsync(0);
      expect(sources.instances).toHaveLength(1);
      const event = sse("task.status", { task_id: "t", parent_task_id: null, conversation_id: "c", stage: null, status: "running", error: null });
      sources.latest()!.emit(event);

      // 斷線 → 100ms → 200ms → 400ms → 400ms（上限）
      for (const [index, wait] of [100, 200, 400, 400].entries()) {
        sources.latest()!.fail();
        await vi.advanceTimersByTimeAsync(wait - 1);
        expect(sources.instances).toHaveLength(index + 1);
        await vi.advanceTimersByTimeAsync(1);
        expect(sources.instances).toHaveLength(index + 2);
        expect(sources.latest()!.url).toContain(`last_event_id=${event.id}`);
      }

      // 連上（onopen）後退避重設為最短間隔
      sources.latest()!.onopen?.(new Event("open"));
      sources.latest()!.fail();
      await vi.advanceTimersByTimeAsync(100);
      expect(sources.instances).toHaveLength(6);
      stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it("沒有 EventSource 的環境不連線", () => {
    const backend = ticketBackend();
    const stop = subscribeProjectEvents("p-1", () => {}, { fetchImpl: backend.fetchImpl });
    stop();
    expect(backend.calls).toEqual([]);
  });
});
