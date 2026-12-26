import type { AiProvider, AiProviderTestResult, AiUsage } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ModelsPage from "@/app/agents/models/page";

import { fail, mockApi, ok } from "./admin-helpers";

vi.mock("next/navigation", () => ({ usePathname: () => "/agents/models" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const IT_ADMIN = ["agents.read", "agents.manage", "ai.usage.read"];
const AUDITOR = ["agents.read", "ai.usage.read"];

const usage = (over: Partial<AiUsage> = {}): AiUsage => ({
  month: "2026-12",
  calls: 42,
  input_tokens: 123456,
  output_tokens: 7890,
  cost_twd: 456.78,
  budget_twd: 3000,
  budget_percent: 15.2,
  unpriced_calls: 0,
  ...over,
});

const provider = (over: Partial<AiProvider> = {}): AiProvider => ({
  name: "anthropic",
  label: "Anthropic Claude",
  implemented: true,
  configured: true,
  default_model: "claude-sonnet-5-5",
  circuit_open: false,
  circuit_retry_after_seconds: 0,
  ...over,
});

const providers = (anthropic: Partial<AiProvider> = {}): AiProvider[] => [
  provider(anthropic),
  provider({ name: "openai", label: "OpenAI", implemented: false, configured: false, default_model: null }),
  provider({ name: "local", label: "本地模型", implemented: false, configured: false, default_model: null }),
];

const testResult: AiProviderTestResult = {
  provider: "anthropic",
  model: "claude-sonnet-5-5",
  reply: "OK",
  input_tokens: 12,
  output_tokens: 3,
  latency_ms: 842,
  cost_twd: 0.0017,
  call_id: "c-1",
};

describe("模型管理頁 /agents/models", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  it("渲染標題、分頁、本月用量與 provider 卡片", async () => {
    mockApi({
      "GET /api/v1/ai/usage": () => ok(usage()),
      "GET /api/v1/ai/providers": () => ok(providers()),
    });
    render(<ModelsPage />);

    expect(screen.getByRole("heading", { level: 1, name: "模型管理" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "AI Agent 中心分頁" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/agents/models");

    const figures = await screen.findByLabelText("本月 AI 用量");
    expect(within(figures).getByTestId("figure-input-tokens")).toHaveTextContent("123,456");
    expect(within(figures).getByTestId("figure-output-tokens")).toHaveTextContent("7,890");
    expect(within(figures).getByTestId("figure-cost")).toHaveTextContent("NT$456.78");
    expect(within(figures).getByTestId("figure-budget")).toHaveTextContent("NT$3,000.00");
    expect(within(figures).getByTestId("figure-budget")).toHaveTextContent("已用 15.2%");

    const anthropic = await screen.findByTestId("provider-anthropic");
    expect(within(anthropic).getByText("已設定")).toBeInTheDocument();
    expect(within(anthropic).getByText("claude-sonnet-5-5")).toBeInTheDocument();
    expect(within(anthropic).getByRole("button", { name: "測試連線" })).toBeEnabled();

    const openai = screen.getByTestId("provider-openai");
    expect(within(openai).getByText("尚未提供（預留）")).toBeInTheDocument();
    expect(within(openai).queryByRole("button")).not.toBeInTheDocument();
  });

  it("成本分項：依 stage 列出呼叫、Token、成本與占比（#55）", async () => {
    mockApi({
      "GET /api/v1/ai/usage": () => ok(usage()),
      "GET /api/v1/ai/usage/stages": () =>
        ok({
          month: "2026-12",
          stages: [
            { stage: "backend", calls: 12, input_tokens: 90000, output_tokens: 30000, cost_twd: 75.5 },
            { stage: "frontend", calls: 4, input_tokens: 20000, output_tokens: 8000, cost_twd: 24.5 },
            { stage: "custom_stage", calls: 1, input_tokens: 10, output_tokens: 5, cost_twd: 0 },
          ],
        }),
      "GET /api/v1/ai/providers": () => ok(providers()),
    });
    render(<ModelsPage />);
    const section = await screen.findByTestId("stage-costs");
    const backend = within(section).getByTestId("stage-cost-backend");
    expect(backend).toHaveTextContent("後端");
    expect(backend).toHaveTextContent("12");
    expect(backend).toHaveTextContent("90,000");
    expect(backend).toHaveTextContent("30,000");
    expect(backend).toHaveTextContent("NT$75.50");
    expect(backend).toHaveTextContent("75.5%");
    expect(within(section).getByTestId("stage-cost-frontend")).toHaveTextContent("24.5%");
    expect(within(section).getByTestId("stage-cost-custom_stage")).toHaveTextContent("custom_stage");
    // 依成本由大到小
    const rows = within(section).getAllByRole("row").slice(1);
    expect(rows.map((r) => r.getAttribute("data-testid"))).toEqual([
      "stage-cost-backend",
      "stage-cost-frontend",
      "stage-cost-custom_stage",
    ]);
  });

  it("成本分項沒有資料時不顯示；沒有 ai.usage.read 時不呼叫", async () => {
    const api = mockApi({
      "GET /api/v1/ai/usage": () => ok(usage()),
      "GET /api/v1/ai/usage/stages": () => ok({ month: "2026-12", stages: [] }),
      "GET /api/v1/ai/providers": () => ok(providers()),
    });
    const { unmount } = render(<ModelsPage />);
    await screen.findByTestId("provider-anthropic");
    await waitFor(() => expect(api.calls.some((c) => c.key === "GET /api/v1/ai/usage/stages")).toBe(true));
    expect(screen.queryByTestId("stage-costs")).not.toBeInTheDocument();
    unmount();

    permissions = ["agents.read"];
    api.calls.length = 0;
    render(<ModelsPage />);
    await screen.findByTestId("provider-anthropic");
    expect(api.calls.some((c) => c.key.includes("/ai/usage"))).toBe(false);
  });

  it("按「測試連線」送出 POST，顯示回應摘要、Token、延遲、成本，並重新載入狀態", async () => {
    const api = mockApi({
      "GET /api/v1/ai/usage": () => ok(usage()),
      "GET /api/v1/ai/providers": () => ok(providers()),
      "POST /api/v1/ai/providers/anthropic/test": () => ok(testResult),
    });
    render(<ModelsPage />);
    const anthropic = await screen.findByTestId("provider-anthropic");
    await userEvent.click(within(anthropic).getByRole("button", { name: "測試連線" }));

    const result = await within(anthropic).findByRole("status", { name: "測試結果" });
    expect(within(result).getByText("連線成功")).toBeInTheDocument();
    expect(within(result).getByText("OK")).toBeInTheDocument();
    expect(within(result).getByText("輸入 12／輸出 3")).toBeInTheDocument();
    expect(within(result).getByText("842 ms")).toBeInTheDocument();
    expect(within(result).getByText("NT$0.0017")).toBeInTheDocument();

    expect(api.calls.filter((c) => c.key === "POST /api/v1/ai/providers/anthropic/test")).toHaveLength(1);
    await waitFor(() =>
      expect(api.calls.filter((c) => c.key === "GET /api/v1/ai/providers")).toHaveLength(2),
    );
  });

  it("測試失敗時顯示後端訊息", async () => {
    mockApi({
      "GET /api/v1/ai/usage": () => ok(usage()),
      "GET /api/v1/ai/providers": () => ok(providers()),
      "POST /api/v1/ai/providers/anthropic/test": () =>
        fail(502, "AI_PROVIDER_UNAVAILABLE", "模型供應商暫時無法使用（已嘗試 4 次）"),
    });
    render(<ModelsPage />);
    const anthropic = await screen.findByTestId("provider-anthropic");
    await userEvent.click(within(anthropic).getByRole("button", { name: "測試連線" }));
    const alert = await within(anthropic).findByRole("alert");
    expect(alert).toHaveTextContent("測試連線失敗");
    expect(alert).toHaveTextContent("模型供應商暫時無法使用（已嘗試 4 次）");
  });

  it("沒有 agents.manage（Auditor）不顯示「測試連線」", async () => {
    permissions = [...AUDITOR];
    mockApi({
      "GET /api/v1/ai/usage": () => ok(usage()),
      "GET /api/v1/ai/providers": () => ok(providers()),
    });
    render(<ModelsPage />);
    const anthropic = await screen.findByTestId("provider-anthropic");
    expect(within(anthropic).getByText("已設定")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "測試連線" })).not.toBeInTheDocument();
  });

  it("沒有 ai.usage.read 不載入也不顯示用量", async () => {
    permissions = ["agents.read"];
    const api = mockApi({ "GET /api/v1/ai/providers": () => ok(providers()) });
    render(<ModelsPage />);
    await screen.findByTestId("provider-anthropic");
    expect(screen.queryByLabelText("本月 AI 用量")).not.toBeInTheDocument();
    expect(api.calls.map((c) => c.key)).toEqual(["GET /api/v1/ai/providers"]);
  });

  it("沒有 agents.read 顯示無權限且不呼叫 API", () => {
    permissions = ["projects.read"];
    const api = mockApi({});
    render(<ModelsPage />);
    expect(screen.getByRole("alert")).toHaveTextContent("沒有權限檢視模型管理");
    expect(api.calls).toHaveLength(0);
  });

  it("未設定 key：顯示「未設定」且測試按鈕停用；超過上限顯示提醒", async () => {
    mockApi({
      "GET /api/v1/ai/usage": () => ok(usage({ budget_percent: 101.5, unpriced_calls: 2 })),
      "GET /api/v1/ai/providers": () => ok(providers({ configured: false })),
    });
    render(<ModelsPage />);
    const anthropic = await screen.findByTestId("provider-anthropic");
    expect(within(anthropic).getByText("未設定")).toBeInTheDocument();
    expect(within(anthropic).getByRole("button", { name: "測試連線" })).toBeDisabled();
    expect(await screen.findByText(/已達每月上限/)).toBeInTheDocument();
    expect(screen.getByText(/有 2 次呼叫的模型沒有設定價格/)).toBeInTheDocument();
  });

  it("熔斷中顯示暫停呼叫", async () => {
    mockApi({
      "GET /api/v1/ai/usage": () => ok(usage()),
      "GET /api/v1/ai/providers": () =>
        ok(providers({ circuit_open: true, circuit_retry_after_seconds: 42 })),
    });
    render(<ModelsPage />);
    const anthropic = await screen.findByTestId("provider-anthropic");
    expect(within(anthropic).getByText("暫停呼叫（42 秒後恢復）")).toBeInTheDocument();
  });

  it("用量載入失敗顯示錯誤", async () => {
    mockApi({
      "GET /api/v1/ai/usage": () => fail(403, "FORBIDDEN", "沒有執行此操作的權限"),
      "GET /api/v1/ai/providers": () => ok(providers()),
    });
    render(<ModelsPage />);
    expect(await screen.findByText("無法載入本月用量")).toBeInTheDocument();
  });
});
