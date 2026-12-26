import type { NotificationPreference } from "@jb-one/shared-types";
import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import {
  effectiveEnabled,
  getNotificationPreferences,
  updateNotificationPreferences,
} from "./notifications-api";

function setup() {
  const data = { channels: [], event_types: [], preferences: [] };
  const fetchImpl = vi.fn(async () => jsonResponse({ success: true, data, meta: {} }));
  const options = clientOptions(fetchImpl as unknown as typeof fetch);
  const last = () => fetchImpl.mock.calls.at(-1) as unknown as [string, RequestInit];
  return { options, last };
}

describe("notifications-api", () => {
  it("getNotificationPreferences：GET 並帶 Bearer", async () => {
    const { options, last } = setup();
    const result = await getNotificationPreferences(options);
    const [url, init] = last();
    expect(url).toBe("http://api.test/api/v1/me/notification-preferences");
    expect(init.method ?? "GET").toBe("GET");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer test-token");
    expect(result.ok).toBe(true);
  });

  it("updateNotificationPreferences：PUT JSON body", async () => {
    const { options, last } = setup();
    const body = {
      preferences: [{ project_id: null, event_type: "agent_task.failed", channel: "teams" as const, enabled: false }],
    };
    await updateNotificationPreferences(body, options);
    const [url, init] = last();
    expect(url).toBe("http://api.test/api/v1/me/notification-preferences");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body as string)).toEqual(body);
  });
});

describe("effectiveEnabled", () => {
  const row = (
    project_id: string | null,
    event_type: string | null,
    enabled: boolean,
    channel: "email" | "teams" = "email",
  ): NotificationPreference => ({ project_id, event_type, channel, enabled });
  const target = { projectId: "p1", eventType: "e1", channel: "email" as const };

  it("沒有任何列：預設開", () => {
    expect(effectiveEnabled([], target)).toBe(true);
  });

  it("依優先順序：專案＋事件 > 專案＋全部事件 > 全部專案＋事件 > 全部專案＋全部事件", () => {
    const all = row(null, null, false);
    const allEvent = row(null, "e1", true);
    const projAll = row("p1", null, false);
    const projEvent = row("p1", "e1", true);
    expect(effectiveEnabled([all], target)).toBe(false);
    expect(effectiveEnabled([all, allEvent], target)).toBe(true);
    expect(effectiveEnabled([all, allEvent, projAll], target)).toBe(false);
    expect(effectiveEnabled([all, allEvent, projAll, projEvent], target)).toBe(true);
  });

  it("只看同一個管道；全部專案查詢不吃專案列", () => {
    expect(effectiveEnabled([row(null, null, false, "teams")], target)).toBe(true);
    expect(effectiveEnabled([row("p1", null, false)], { ...target, projectId: null })).toBe(true);
  });
});
