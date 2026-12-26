import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import RulesRoute from "@/app/ops/rules/page";

import { fail, mockApi, ok } from "./admin-helpers";
import { rule, silence } from "./ops-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/ops/rules" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: "u-me", permissions }, signOut: async () => {} }),
}));

const MANAGER = ["ops.overview.read", "ops.incidents.read", "ops.rules.manage"];

const rules = () => [
  rule(),
  rule({
    code: "disk_usage",
    name: "磁碟使用率",
    enabled: false,
    severity: "medium",
    thresholds: { percent: 85 },
    threshold_specs: [{ key: "percent", label: "使用率", unit: "%", default: 85, minimum: 50, maximum: 99, integer: true }],
    silences: [silence({ id: "s-9", rule_code: "disk_usage", reason: "擴充磁碟", active: true })],
  }),
];

const change = (r = rule()) => ok({ rule: r, rules_sync: "queued" });

describe("告警規則頁 /ops/rules", () => {
  beforeEach(() => {
    permissions = [...MANAGER];
  });

  it("渲染規則、閾值（含單位與範圍）、嚴重度、啟用開關與靜音時段", async () => {
    mockApi({ "GET /api/v1/ops/alert-rules": () => ok(rules()) });
    render(<RulesRoute />);

    expect(screen.getByRole("heading", { level: 1, name: "告警規則" })).toBeInTheDocument();
    const api = within(await screen.findByTestId("rule-api_5xx_ratio"));
    expect(api.getByLabelText("5xx 比例（%）")).toHaveValue(2);
    expect(api.getByLabelText("嚴重度")).toHaveValue("high");
    expect(api.getByRole("switch", { name: "啟用 API 5xx 比例" })).toBeChecked();

    const disk = within(screen.getByTestId("rule-disk_usage"));
    expect(disk.getByRole("switch", { name: "啟用 磁碟使用率" })).not.toBeChecked();
    expect(disk.getByText("已停用")).toBeInTheDocument();
    expect(disk.getByTestId("silence-s-9")).toHaveTextContent("擴充磁碟");
    expect(disk.getByTestId("silence-s-9")).toHaveTextContent("靜音中");
  });

  it("改閾值與嚴重度：只送有變的欄位", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/ops/alert-rules": () => ok(rules()),
      "PATCH /api/v1/ops/alert-rules/api_5xx_ratio": () => change(),
    });
    render(<RulesRoute />);
    const card = within(await screen.findByTestId("rule-api_5xx_ratio"));
    const save = card.getByRole("button", { name: "儲存 API 5xx 比例" });
    expect(save).toBeDisabled();

    const input = card.getByLabelText("5xx 比例（%）");
    await user.clear(input);
    await user.type(input, "3.5");
    await user.selectOptions(card.getByLabelText("嚴重度"), "critical");
    await user.click(save);

    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === "PATCH")!.body!)).toEqual({
      thresholds: { ratio_percent: 3.5 },
      severity: "critical",
    });
    expect(await screen.findByRole("status")).toHaveTextContent("已送出規則同步");
  });

  it("閾值超出範圍或不是整數：不送出並說明", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({ "GET /api/v1/ops/alert-rules": () => ok(rules()) });
    render(<RulesRoute />);
    const card = within(await screen.findByTestId("rule-disk_usage"));
    const input = card.getByLabelText("使用率（%）");
    await user.clear(input);
    await user.type(input, "120");
    await user.click(card.getByRole("button", { name: "儲存 磁碟使用率" }));
    expect(card.getByRole("alert")).toHaveTextContent("使用率要在 50～99 % 之間");
    await user.clear(input);
    await user.type(input, "80.5");
    await user.click(card.getByRole("button", { name: "儲存 磁碟使用率" }));
    expect(card.getByRole("alert")).toHaveTextContent("要是整數");
    expect(calls.some((c) => c.method === "PATCH")).toBe(false);
  });

  it("後端驗證失敗（422）：顯示後端訊息", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/ops/alert-rules": () => ok(rules()),
      "PATCH /api/v1/ops/alert-rules/api_5xx_ratio": () => fail(422, "VALIDATION_ERROR", "閾值超出範圍"),
    });
    render(<RulesRoute />);
    const card = within(await screen.findByTestId("rule-api_5xx_ratio"));
    await user.selectOptions(card.getByLabelText("嚴重度"), "low");
    await user.click(card.getByRole("button", { name: "儲存 API 5xx 比例" }));
    expect(await card.findByText("閾值超出範圍")).toBeInTheDocument();
  });

  it("啟用／停用開關：呼叫 enable／disable 並重新載入", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/ops/alert-rules": () => ok(rules()),
      "POST /api/v1/ops/alert-rules/api_5xx_ratio/disable": () => change(rule({ enabled: false })),
      "POST /api/v1/ops/alert-rules/disk_usage/enable": () => change(),
    });
    render(<RulesRoute />);
    await user.click(await screen.findByRole("switch", { name: "啟用 API 5xx 比例" }));
    await waitFor(() => expect(calls.some((c) => c.key.endsWith("/api_5xx_ratio/disable"))).toBe(true));
    await user.click(screen.getByRole("switch", { name: "啟用 磁碟使用率" }));
    await waitFor(() => expect(calls.some((c) => c.key.endsWith("/disk_usage/enable"))).toBe(true));
    expect(calls.filter((c) => c.key === "GET /api/v1/ops/alert-rules").length).toBeGreaterThanOrEqual(3);
  });

  it("新增靜音時段：送出 rule_code、起訖（UTC）與原因", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/ops/alert-rules": () => ok(rules()),
      "POST /api/v1/ops/silences": () => ok(silence(), {}, 201),
    });
    render(<RulesRoute />);
    const card = within(await screen.findByTestId("rule-api_5xx_ratio"));
    await user.type(card.getByLabelText("開始"), "2026-12-30T01:00");
    await user.type(card.getByLabelText("結束"), "2026-12-30T03:00");
    await user.type(card.getByLabelText("原因"), "排程維護");
    await user.click(card.getByRole("button", { name: "新增 API 5xx 比例 靜音時段" }));

    await waitFor(() => expect(calls.some((c) => c.key === "POST /api/v1/ops/silences")).toBe(true));
    const body = JSON.parse(calls.find((c) => c.key === "POST /api/v1/ops/silences")!.body!);
    expect(body.rule_code).toBe("api_5xx_ratio");
    expect(body.reason).toBe("排程維護");
    expect(new Date(body.ends_at).getTime() - new Date(body.starts_at).getTime()).toBe(2 * 3600 * 1000);
  });

  it("靜音時段：結束早於開始、沒填原因都不送出", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({ "GET /api/v1/ops/alert-rules": () => ok(rules()) });
    render(<RulesRoute />);
    const card = within(await screen.findByTestId("rule-api_5xx_ratio"));
    await user.type(card.getByLabelText("開始"), "2026-12-30T03:00");
    await user.type(card.getByLabelText("結束"), "2026-12-30T01:00");
    await user.type(card.getByLabelText("原因"), "x");
    await user.click(card.getByRole("button", { name: "新增 API 5xx 比例 靜音時段" }));
    expect(card.getByRole("alert")).toHaveTextContent("結束時間要晚於開始時間");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("刪除靜音時段", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/ops/alert-rules": () => ok(rules()),
      "DELETE /api/v1/ops/silences/s-9": () => ok(silence({ id: "s-9" })),
    });
    render(<RulesRoute />);
    await user.click(await screen.findByRole("button", { name: "刪除靜音時段：擴充磁碟" }));
    await waitFor(() => expect(calls.some((c) => c.key === "DELETE /api/v1/ops/silences/s-9")).toBe(true));
  });

  it("只有 ops.incidents.read（唯讀）：看得到規則，沒有開關可改、儲存與新增靜音", async () => {
    permissions = ["ops.incidents.read"];
    mockApi({ "GET /api/v1/ops/alert-rules": () => ok(rules()) });
    render(<RulesRoute />);
    await screen.findByTestId("rule-disk_usage");
    expect(screen.getByText(/唯讀/)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "啟用 磁碟使用率" })).toBeDisabled();
    expect(screen.getByLabelText("使用率（%）")).toBeDisabled();
    expect(screen.queryByRole("button", { name: /^儲存/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /新增.*靜音/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /刪除靜音/ })).not.toBeInTheDocument();
  });

  it("一般成員：沒有權限，不打 API", () => {
    permissions = ["projects.read"];
    const { fn } = mockApi({});
    render(<RulesRoute />);
    expect(screen.getByRole("alert")).toHaveTextContent("沒有權限檢視告警規則");
    expect(fn).not.toHaveBeenCalled();
  });
});
