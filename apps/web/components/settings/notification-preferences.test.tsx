import type { NotificationPreference, NotificationPreferencesData } from "@jb-one/shared-types";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { apiFail, apiOk, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import { NotificationPreferences } from "./notification-preferences";

const asFetch = (fn: unknown) => fn as typeof fetch & ReturnType<typeof vi.fn>;

const base: NotificationPreferencesData = {
  channels: [
    { code: "email", label: "Email" },
    { code: "teams", label: "Teams" },
  ],
  event_types: [
    { code: "specification.confirmed", label: "規格文件確認" },
    { code: "agent_task.failed", label: "AI 任務失敗" },
  ],
  preferences: [],
};
const withPrefs = (preferences: NotificationPreference[]) => ({ ...base, preferences });

function setup(initial: NotificationPreferencesData) {
  // GET 回 initial；PUT 回送出的列（模擬後端整份取代）。
  const fetchImpl = asFetch(
    vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === "PUT"
        ? jsonResponse(apiOk({ ...initial, preferences: JSON.parse(init.body as string).preferences }))
        : jsonResponse(apiOk(initial)),
    ),
  );
  render(<NotificationPreferences clientOptions={clientOptions(fetchImpl)} />);
  const puts = () =>
    fetchImpl.mock.calls.filter((call: unknown[]) => (call[1] as RequestInit | undefined)?.method === "PUT") as unknown as [
      string,
      RequestInit,
    ][];
  return { fetchImpl, puts };
}

describe("NotificationPreferences", () => {
  it("載入後顯示事件 × 管道開關；沒有偏好列時全部勾選", async () => {
    setup(base);
    expect(await screen.findByRole("heading", { name: "通知偏好" })).toBeInTheDocument();
    for (const event of ["全部事件", "規格文件確認", "AI 任務失敗"]) {
      for (const channel of ["Email", "Teams"]) {
        expect(screen.getByRole("checkbox", { name: `${event} – ${channel}` })).toBeChecked();
      }
    }
    expect(screen.getByRole("button", { name: "儲存" })).toBeDisabled();
  });

  it("關掉某格後儲存：PUT 只送明確設定的列，並顯示已儲存", async () => {
    const { puts } = setup(base);
    await userEvent.click(await screen.findByRole("checkbox", { name: "AI 任務失敗 – Teams" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByText("已儲存")).toBeInTheDocument();
    expect(puts()).toHaveLength(1);
    const [url, init] = puts()[0]!;
    expect(url).toBe("http://api.test/api/v1/me/notification-preferences");
    expect(JSON.parse(init.body as string)).toEqual({
      preferences: [{ project_id: null, event_type: "agent_task.failed", channel: "teams", enabled: false }],
    });
  });

  it("事件列沒有明確設定時繼承「全部事件」；明確設定的列不受影響；專案列原樣保留", async () => {
    const projectRow: NotificationPreference = {
      project_id: "p-1",
      event_type: null,
      channel: "email",
      enabled: false,
    };
    const { puts } = setup(
      withPrefs([
        { project_id: null, event_type: null, channel: "email", enabled: false },
        { project_id: null, event_type: "agent_task.failed", channel: "email", enabled: true },
        projectRow,
      ]),
    );
    expect(await screen.findByRole("checkbox", { name: "全部事件 – Email" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "規格文件確認 – Email" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "AI 任務失敗 – Email" })).toBeChecked();
    expect(screen.getAllByText("沿用全部事件")).toHaveLength(3); // 規格文件確認 Email、兩事件的 Teams 是繼承預設（開）

    // 把 Teams 的「全部事件」關掉：沒明確設定的事件列跟著關
    await userEvent.click(screen.getByRole("checkbox", { name: "全部事件 – Teams" }));
    expect(screen.getByRole("checkbox", { name: "規格文件確認 – Teams" })).not.toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    await screen.findByText("已儲存");
    const body = JSON.parse(puts()[0]![1].body as string) as { preferences: NotificationPreference[] };
    expect(body.preferences).toHaveLength(4);
    expect(body.preferences).toEqual(
      expect.arrayContaining([
        projectRow,
        { project_id: null, event_type: null, channel: "email", enabled: false },
        { project_id: null, event_type: "agent_task.failed", channel: "email", enabled: true },
        { project_id: null, event_type: null, channel: "teams", enabled: false },
      ]),
    );
  });

  it("事件列切回與「全部事件」相同的值：改回沿用，不送該列", async () => {
    const { puts } = setup(base);
    const box = await screen.findByRole("checkbox", { name: "規格文件確認 – Email" });
    await userEvent.click(box);
    await userEvent.click(box);
    await userEvent.click(screen.getByRole("checkbox", { name: "全部事件 – Teams" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    await screen.findByText("已儲存");
    expect(JSON.parse(puts()[0]![1].body as string).preferences).toEqual([
      { project_id: null, event_type: null, channel: "teams", enabled: false },
    ]);
  });

  it("載入失敗：顯示後端錯誤訊息", async () => {
    const fetchImpl = asFetch(vi.fn(async () => jsonResponse(apiFail("INTERNAL_ERROR", "資料庫忙碌中"), 500)));
    render(<NotificationPreferences clientOptions={clientOptions(fetchImpl)} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("資料庫忙碌中");
  });

  it("儲存失敗：顯示後端錯誤訊息，按鈕仍可再按", async () => {
    const fetchImpl = asFetch(
      vi.fn(async (_url: string, init?: RequestInit) =>
        init?.method === "PUT"
          ? jsonResponse(apiFail("VALIDATION_ERROR", "event_type 不在清單"), 422)
          : jsonResponse(apiOk(base)),
      ),
    );
    render(<NotificationPreferences clientOptions={clientOptions(fetchImpl)} />);
    await userEvent.click(await screen.findByRole("checkbox", { name: "全部事件 – Email" }));
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("event_type 不在清單");
    expect(screen.getByRole("button", { name: "儲存" })).toBeEnabled();
    expect(screen.queryByText("已儲存")).not.toBeInTheDocument();
  });
});
