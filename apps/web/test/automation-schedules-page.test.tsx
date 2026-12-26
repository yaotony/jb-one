import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import AutomationSchedulesPage from "@/app/automation/schedules/page";
import { formatTimestamp } from "@/components/admin/audit-admin";

import { mockApi, ok } from "./admin-helpers";
import { flow } from "./automation-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/automation/schedules" }));

vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions: ["automation.read"] }, signOut: async () => {} }),
}));

describe("自動化中心 › 排程管理 /automation/schedules", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("只查排程型，顯示 cron 人話、下次執行與時區", async () => {
    const items = [
      flow({
        id: "f-1",
        name: "每日報表",
        trigger_event_type: "schedule.tick",
        cron: "0 9 * * 1-5",
        status: "active",
        next_run_at: "2026-12-28T01:00:00Z",
      }),
      flow({ id: "f-2", name: "月結", trigger_event_type: "schedule.tick", cron: "0 6 1 * *", status: "disabled" }),
    ];
    const { calls } = mockApi({
      "GET /api/v1/automation-flows": () =>
        ok(items, { page: 1, page_size: 100, total: 2, schedule_timezone: "Asia/Taipei" }),
    });
    render(<AutomationSchedulesPage />);
    const tabs = screen.getByRole("navigation", { name: "自動化中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/automation/schedules");

    await screen.findByRole("table", { name: "排程清單" });
    expect(calls[0]!.url.searchParams.get("has_schedule")).toBe("true");
    expect(screen.getByText(/cron 以/)).toHaveTextContent("Asia/Taipei");
    const daily = screen.getByTestId("schedule-f-1");
    expect(daily).toHaveTextContent("0 9 * * 1-5");
    expect(daily).toHaveTextContent("每週一至週五 09:00");
    expect(daily).toHaveTextContent(formatTimestamp("2026-12-28T01:00:00Z"));
    const monthly = screen.getByTestId("schedule-f-2");
    expect(monthly).toHaveTextContent("每月 1 日 06:00");
    expect(monthly).toHaveTextContent("未啟用");
  });

  it("沒有排程時顯示空狀態", async () => {
    mockApi({ "GET /api/v1/automation-flows": () => ok([], { total: 0, schedule_timezone: "Asia/Taipei" }) });
    render(<AutomationSchedulesPage />);
    expect(await screen.findByText("還沒有排程流程")).toBeInTheDocument();
  });
});
