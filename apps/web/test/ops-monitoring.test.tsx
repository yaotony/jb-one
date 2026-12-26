import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import MonitoringRoute from "@/app/ops/monitoring/page";

import { mockApi, ok } from "./admin-helpers";
import { overview } from "./ops-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/ops/monitoring" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: "u-me", permissions }, signOut: async () => {} }),
}));

describe("系統監控頁 /ops/monitoring", () => {
  beforeEach(() => {
    permissions = ["ops.overview.read", "ops.incidents.read", "ops.rules.manage"];
  });

  it("渲染服務健康、24 小時 5xx／P95、佇列、Gateway、磁碟、最近備份與異常數", async () => {
    mockApi({ "GET /api/v1/ops/overview": () => ok(overview()) });
    render(<MonitoringRoute />);

    expect(screen.getByRole("heading", { level: 1, name: "系統監控" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "維運中心分頁" });
    expect(within(tabs).getAllByRole("link").map((a) => a.textContent)).toEqual(["系統監控", "異常紀錄", "告警規則"]);
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", "/ops/monitoring");

    const health = await screen.findByTestId("service-health");
    expect(within(screen.getByTestId("service-api")).getByText("正常")).toBeInTheDocument();
    expect(within(screen.getByTestId("service-worker")).getByText("部分異常")).toBeInTheDocument();
    expect(within(screen.getByTestId("service-redis")).getByText("停止")).toBeInTheDocument();
    expect(within(health).getByTestId("dependency-database")).toHaveTextContent("正常");
    expect(within(health).getByTestId("dependency-redis")).toHaveTextContent("無法連線");

    expect(screen.getByTestId("metric-5xx")).toHaveTextContent("0.35");
    expect(screen.getByTestId("metric-5xx")).toHaveTextContent("120,000");
    expect(screen.getByTestId("metric-p95")).toHaveTextContent("312");
    expect(screen.getByTestId("metric-queues")).toHaveTextContent("agents");
    expect(screen.getByTestId("metric-queues")).toHaveTextContent("4");
    expect(screen.getByTestId("metric-gateway")).toHaveTextContent("熔斷中 42 秒");
    expect(screen.getByTestId("metric-disks")).toHaveTextContent("91.5%");
    expect(screen.getByTestId("metric-backup")).toHaveTextContent("成功");
    expect(screen.getByTestId("metric-backup")).toHaveTextContent("5.0 MB");
    expect(screen.getByTestId("metric-incidents")).toHaveTextContent("2");
    expect(screen.getByTestId("metric-incidents")).toHaveTextContent("嚴重 1");
  });

  it("每個指標有 Grafana 連結，新分頁開啟，網址來自後端設定", async () => {
    mockApi({ "GET /api/v1/ops/overview": () => ok(overview()) });
    render(<MonitoringRoute />);
    await screen.findByTestId("metric-5xx");

    const link = screen.getByRole("link", { name: "在 Grafana 開啟：5xx 比例（24 小時）" });
    expect(link).toHaveAttribute("href", "http://grafana.test/d/jb-one-platform-overview");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
    expect(screen.getByRole("link", { name: "在 Grafana 開啟：磁碟使用率" })).toHaveAttribute(
      "href",
      "http://grafana.test/d/jb-one-capacity",
    );
    expect(screen.getByRole("link", { name: "在 Grafana 開啟：佇列長度" })).toHaveAttribute(
      "href",
      "http://grafana.test/d/jb-one-ai-tasks",
    );
  });

  it("沒設定 Grafana 網址：不產生連結，並說明原因", async () => {
    mockApi({ "GET /api/v1/ops/overview": () => ok(overview({ links: { grafana: null } })) });
    render(<MonitoringRoute />);
    await screen.findByTestId("metric-5xx");
    expect(screen.queryByRole("link", { name: /Grafana/ })).not.toBeInTheDocument();
    expect(screen.getByText(/尚未設定 Grafana 網址/)).toBeInTheDocument();
  });

  it("Prometheus 查不到：指標顯示「無資料」，不是 0；0 筆異常顯示「無異常」", async () => {
    mockApi({
      "GET /api/v1/ops/overview": () =>
        ok(
          overview({
            prometheus: { available: false, error: "連線逾時" },
            active_alerts: null,
            services: [],
            http: { requests_24h: null, error_ratio_24h: null, p95_ms_24h: null },
            queues: [{ name: "agents", length: null }],
            ai_gateway: [],
            disks: [],
            last_backup: null,
            incidents: { open_total: 0, by_severity: { critical: 0, high: 0, medium: 0, low: 0 } },
          }),
        ),
    });
    render(<MonitoringRoute />);

    expect(await screen.findByText("Prometheus 目前查不到")).toBeInTheDocument();
    for (const id of ["metric-5xx", "metric-p95", "metric-gateway", "metric-disks"]) {
      expect(screen.getByTestId(id)).toHaveTextContent("無資料");
    }
    expect(screen.getByTestId("metric-queues")).toHaveTextContent("無資料");
    expect(screen.getByTestId("metric-5xx")).not.toHaveTextContent("0.00");
    expect(screen.getByTestId("metric-backup")).toHaveTextContent("尚無備份紀錄");
    expect(screen.getByTestId("metric-incidents")).toHaveTextContent("無異常");
    expect(screen.queryByTestId("active-alerts")).not.toBeInTheDocument();
  });

  it("沒有 ops.overview.read：顯示沒有權限，也不打 API", () => {
    permissions = ["projects.read"];
    const { fn } = mockApi({});
    render(<MonitoringRoute />);
    expect(screen.getByRole("alert")).toHaveTextContent("沒有權限檢視系統監控");
    expect(fn).not.toHaveBeenCalled();
    expect(screen.queryByRole("navigation", { name: "維運中心分頁" })?.querySelectorAll("a")).toHaveLength(0);
  });
});
