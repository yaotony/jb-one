import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeNotification } from "@/test/release-fixtures";

import { badgeText, NotificationBell, notificationTarget } from "./notification-bell";

const push = vi.fn();
vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard", useRouter: () => ({ push }) }));

let authStatus = "authenticated";
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: authStatus, me: null, signOut: async () => {} }),
}));

const LIST = "GET /api/v1/notifications";

const items = [
  makeNotification(),
  makeNotification({ id: "n-2", title: "異常已處理", resource_type: "incident", resource_id: "i-1" }),
  makeNotification({
    id: "n-3",
    title: "應用已發布",
    resource_type: "application",
    resource_id: "a-1",
    read_at: "2026-12-26T05:00:00Z",
  }),
  makeNotification({ id: "n-4", title: "其他通知", resource_type: "other", resource_id: null, link: "/settings", read_at: "2026-12-26T05:00:00Z" }),
];

function listRoute(unread = 2, data = items) {
  return { [LIST]: () => ok(data, { unread, total: data.length }) };
}

describe("notificationTarget", () => {
  it("依 resource_type 導頁；其他用 link；沒有就不導", () => {
    expect(notificationTarget({ resource_type: "release_request", resource_id: "r-1", link: null })).toBe("/applications/releases/r-1");
    expect(notificationTarget({ resource_type: "incident", resource_id: "i-1", link: null })).toBe("/ops/incidents/i-1");
    expect(notificationTarget({ resource_type: "application", resource_id: "a-1", link: null })).toBe("/applications/a-1?tab=releases");
    expect(notificationTarget({ resource_type: "x", resource_id: null, link: "/settings" })).toBe("/settings");
    expect(notificationTarget({ resource_type: "x", resource_id: null, link: "https://evil.example" })).toBeNull();
    expect(notificationTarget({ resource_type: null, resource_id: null, link: null })).toBeNull();
  });

  it("徽章：>99 顯示 99+", () => {
    expect(badgeText(5)).toBe("5");
    expect(badgeText(100)).toBe("99+");
  });
});

describe("NotificationBell", () => {
  beforeEach(() => {
    push.mockClear();
    authStatus = "authenticated";
    vi.unstubAllGlobals();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("未讀數徽章與 aria-label；0 則時不顯示徽章", async () => {
    mockApi(listRoute(3));
    const { unmount } = render(<NotificationBell />);
    const button = await screen.findByRole("button", { name: "通知（3 則未讀）" });
    expect(screen.getByTestId("notification-badge")).toHaveTextContent("3");
    expect(button).toHaveAttribute("aria-expanded", "false");
    unmount();

    mockApi(listRoute(0, []));
    render(<NotificationBell />);
    await screen.findByRole("button", { name: "通知" });
    await waitFor(() => expect(screen.queryByTestId("notification-badge")).not.toBeInTheDocument());
  });

  it("超過 99 則顯示 99+", async () => {
    mockApi(listRoute(150));
    render(<NotificationBell />);
    await screen.findByRole("button", { name: "通知（150 則未讀）" });
    expect(screen.getByTestId("notification-badge")).toHaveTextContent("99+");
  });

  it("未登入：不請求、按鈕 disabled", () => {
    authStatus = "anonymous";
    const api = mockApi(listRoute());
    render(<NotificationBell />);
    expect(screen.getByRole("button", { name: "通知" })).toBeDisabled();
    expect(api.calls).toHaveLength(0);
  });

  it("請求失敗：安靜處理，沒有徽章也沒有錯誤", async () => {
    const api = mockApi({ [LIST]: () => fail(500, "INTERNAL_ERROR", "壞了") });
    render(<NotificationBell />);
    await waitFor(() => expect(api.calls).toHaveLength(1));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByTestId("notification-badge")).not.toBeInTheDocument();
  });

  it("開啟下拉：未讀標示；Esc 與點外面都會關閉", async () => {
    const api = mockApi(listRoute());
    const u = userEvent.setup();
    render(
      <div>
        <p>外面</p>
        <NotificationBell />
      </div>,
    );
    const button = await screen.findByRole("button", { name: "通知（2 則未讀）" });
    expect(api.calls[0]!.url.searchParams.get("page_size")).toBe("10");
    await u.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    const panel = screen.getByRole("region", { name: "通知列表" });
    const rows = within(panel).getAllByRole("button", { name: /有發布申請等你核准|異常已處理|應用已發布|其他通知/ });
    expect(rows[0]).toHaveAttribute("data-unread", "true");
    expect(rows[0]).toHaveTextContent("未讀：");
    expect(rows[2]).toHaveAttribute("data-unread", "false");

    await u.keyboard("{Escape}");
    expect(screen.queryByRole("region", { name: "通知列表" })).not.toBeInTheDocument();
    expect(button).toHaveAttribute("aria-expanded", "false");

    await u.click(button);
    expect(screen.getByRole("region", { name: "通知列表" })).toBeInTheDocument();
    await u.click(screen.getByText("外面"));
    expect(screen.queryByRole("region", { name: "通知列表" })).not.toBeInTheDocument();
  });

  it("點一則未讀：POST read、徽章減一、依 resource_type 導頁", async () => {
    const api = mockApi({
      ...listRoute(),
      "POST /api/v1/notifications/n-1/read": () => ok(makeNotification({ read_at: "2026-12-27T00:00:00Z" })),
    });
    const u = userEvent.setup();
    render(<NotificationBell />);
    await u.click(await screen.findByRole("button", { name: "通知（2 則未讀）" }));
    await u.click(screen.getByRole("button", { name: /有發布申請等你核准/ }));
    expect(push).toHaveBeenCalledWith("/applications/releases/r-1");
    await waitFor(() => expect(api.calls.some((c) => c.key === "POST /api/v1/notifications/n-1/read")).toBe(true));
    expect(await screen.findByRole("button", { name: "通知（1 則未讀）" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "通知列表" })).not.toBeInTheDocument();
  });

  it("incident 與 application 的導頁；已讀的不再 POST；沒有目的地的不導頁", async () => {
    const api = mockApi({
      ...listRoute(),
      "POST /api/v1/notifications/n-2/read": () => ok(makeNotification({ id: "n-2" })),
    });
    const u = userEvent.setup();
    render(<NotificationBell />);
    const open = async () => u.click(await screen.findByRole("button", { name: /^通知/ }));
    await open();
    await u.click(screen.getByRole("button", { name: /異常已處理/ }));
    expect(push).toHaveBeenLastCalledWith("/ops/incidents/i-1");
    await open();
    await u.click(screen.getByRole("button", { name: /應用已發布/ }));
    expect(push).toHaveBeenLastCalledWith("/applications/a-1?tab=releases");
    await open();
    await u.click(screen.getByRole("button", { name: /其他通知/ }));
    expect(push).toHaveBeenLastCalledWith("/settings");
    expect(api.calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("全部已讀：POST read-all，徽章消失", async () => {
    const api = mockApi({
      ...listRoute(),
      "POST /api/v1/notifications/read-all": () => ok({ updated: 2 }),
    });
    const u = userEvent.setup();
    render(<NotificationBell />);
    await u.click(await screen.findByRole("button", { name: "通知（2 則未讀）" }));
    await u.click(screen.getByRole("button", { name: "全部已讀" }));
    await waitFor(() => expect(api.calls.some((c) => c.key === "POST /api/v1/notifications/read-all")).toBe(true));
    expect(await screen.findByRole("button", { name: "通知" })).toBeInTheDocument();
    expect(screen.queryByTestId("notification-badge")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "全部已讀" })).toBeDisabled();
  });

  it("每 60 秒重新取得；視窗取得焦點與頁籤變可見時也重新取得", async () => {
    vi.useFakeTimers();
    const api = mockApi(listRoute());
    render(<NotificationBell />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.calls).toHaveLength(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(59_000);
    });
    expect(api.calls).toHaveLength(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(api.calls).toHaveLength(2);

    await act(async () => {
      fireEvent.focus(window);
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.calls).toHaveLength(3);

    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.calls).toHaveLength(4);
  });

  it("卸載後不再輪詢", async () => {
    vi.useFakeTimers();
    const api = mockApi(listRoute());
    const { unmount } = render(<NotificationBell />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    unmount();
    await vi.advanceTimersByTimeAsync(180_000);
    fireEvent.focus(window);
    expect(api.calls).toHaveLength(1);
  });
});
