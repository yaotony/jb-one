import type { AiUsage } from "@jb-one/shared-types";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, ok } from "@/test/project-fixtures";
import { AiBudgetBanner } from "./ai-budget-banner";

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const usage = (overrides: Partial<AiUsage> = {}): AiUsage => ({
  month: "2026-12",
  calls: 120,
  input_tokens: 1_000_000,
  output_tokens: 300_000,
  cost_twd: 3050,
  budget_twd: 3000,
  budget_percent: 101.7,
  unpriced_calls: 0,
  ...overrides,
});

function backend(data: AiUsage) {
  return vi.fn(async () => jsonResponse(ok(data))) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
}

describe("AiBudgetBanner（每月成本上限，#29）", () => {
  beforeEach(() => {
    permissions = ["ai.usage.read"];
  });

  it("達上限：顯示警示橫幅與金額", async () => {
    const fetchImpl = backend(usage());
    render(<AiBudgetBanner clientOptions={clientOptions(fetchImpl)} />);
    const banner = await screen.findByRole("alert");
    expect(banner).toHaveAttribute("data-level", "exceeded");
    expect(banner).toHaveTextContent("本月 AI 成本已達上限，新的 AI 任務暫停受理");
    expect(banner).toHaveTextContent("NT$3,050");
    expect(banner).toHaveTextContent("NT$3,000");
    expect(fetchImpl.mock.calls[0]?.[0]).toBe("http://api.test/api/v1/ai/usage");
  });

  it("80% 以上先提醒", async () => {
    render(<AiBudgetBanner clientOptions={clientOptions(backend(usage({ cost_twd: 2500, budget_percent: 83.3 })))} />);
    const banner = await screen.findByTestId("ai-budget-banner");
    expect(banner).toHaveAttribute("data-level", "warn");
    expect(banner).toHaveTextContent("本月 AI 成本已用 83.3%");
  });

  it("還很安全：不顯示", async () => {
    const fetchImpl = backend(usage({ cost_twd: 300, budget_percent: 10 }));
    render(<AiBudgetBanner clientOptions={clientOptions(fetchImpl)} />);
    await waitFor(() => expect(fetchImpl).toHaveBeenCalled());
    expect(screen.queryByTestId("ai-budget-banner")).not.toBeInTheDocument();
  });

  it("沒有 ai.usage.read：不呼叫 API 也不顯示", () => {
    permissions = [];
    const fetchImpl = backend(usage());
    render(<AiBudgetBanner clientOptions={clientOptions(fetchImpl)} />);
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(screen.queryByTestId("ai-budget-banner")).not.toBeInTheDocument();
  });
});
