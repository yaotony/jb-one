import type { TaskEvent } from "@jb-one/shared-types";

import type { EventSourceLike } from "@/lib/tasks-api";

/** 假的 EventSource：測試用 `emit()` 推事件、`fail()` 模擬斷線。 */
export class FakeEventSource implements EventSourceLike {
  readonly listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>();
  onerror: ((event: Event) => void) | null = null;
  onopen: ((event: Event) => void) | null = null;
  closed = false;

  constructor(readonly url: string) {}

  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close(): void {
    this.closed = true;
  }

  /** 任務事件或維運事件（只要有 `event_type`）。 */
  emit(event: { event_type: string }): void {
    for (const listener of this.listeners.get(event.event_type) ?? []) {
      listener(new MessageEvent(event.event_type, { data: JSON.stringify(event) }));
    }
  }

  fail(): void {
    this.onerror?.(new Event("error"));
  }
}

export function fakeEventSources() {
  const instances: FakeEventSource[] = [];
  const factory = (url: string) => {
    const source = new FakeEventSource(url);
    instances.push(source);
    return source;
  };
  return { instances, factory, latest: () => instances[instances.length - 1] };
}

let eventSeq = 100;

/** 組一個 SSE 事件（id 遞增）。 */
export function sse<T extends TaskEvent["event_type"]>(
  eventType: T,
  payload: Extract<TaskEvent, { event_type: T }>["payload"],
  taskId = "t-1",
): TaskEvent {
  eventSeq += 1;
  return {
    id: eventSeq,
    task_id: taskId,
    project_id: "p-1",
    event_type: eventType,
    payload,
    created_at: "2026-12-25T03:00:00Z",
  } as TaskEvent;
}
