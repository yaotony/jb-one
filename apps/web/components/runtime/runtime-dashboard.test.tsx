import type { Dsl, RuntimeDashboardData } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { apiFail, jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import { manifest, ok, routedFetch, RT } from "@/test/runtime-fixtures";

import { formatMetric, RuntimeDashboardPage } from "./runtime-dashboard";

const page: Dsl.DashboardPage = { code: "overview", type: "dashboard", title: "需求總覽", dashboard: "board" };

function renderDashboard(data: () => Response) {
  const fetchImpl = routedFetch({ [`GET ${RT}/dashboards/board`]: data });
  render(
    <RuntimeDashboardPage code="it_request" manifest={manifest} page={page} title="需求總覽" clientOptions={clientOptions(fetchImpl)} />,
  );
  return fetchImpl;
}

const base = { code: "board", name: "總覽", generated_at: "2026-12-26T03:00:00+00:00" };

describe("formatMetric", () => {
  it("整數、decimal 字串加千分位，小數位原樣保留；沒有值是 0", () => {
    expect(formatMetric(1234567)).toBe("1,234,567");
    expect(formatMetric("1234.50")).toBe("1,234.50");
    expect(formatMetric("0.0")).toBe("0.0");
    expect(formatMetric("-9876543.21")).toBe("-9,876,543.21");
    expect(formatMetric(null)).toBe("0");
  });
});

describe("RuntimeDashboardPage", () => {
  it("count／sum 是數字卡，group_by 是分組長條（label／value），長條寬度依比例", async () => {
    const data: RuntimeDashboardData = {
      ...base,
      widgets: [
        { code: "total", type: "count", title: "需求總數", entity: "work_request", value: 12 },
        { code: "hours", type: "sum", title: "預估工時合計", entity: "work_request", field: "estimated_hours", value: "1234.50" },
        {
          code: "by_state",
          type: "group_by",
          title: "各狀態件數",
          entity: "work_request",
          group_by: "state",
          aggregate: "count",
          field: null,
          groups: [
            { key: "draft", label: "草稿", value: 4 },
            { key: "closed", label: "已結案", value: 8 },
            { key: null, label: "（未填）", value: 0 },
          ],
        },
      ],
    };
    const fetchImpl = renderDashboard(() => ok(data));
    expect(await screen.findByTestId("widget-total")).toHaveTextContent("需求總數12");
    expect(screen.getByTestId("widget-hours")).toHaveTextContent("1,234.50");
    expect(fetchImpl.mock.calls[0]?.[0]).toContain("/dashboards/board?env=test");

    const chart = screen.getByRole("region", { name: "各狀態件數" });
    const rows = within(chart).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("草稿");
    expect(rows[1]).toHaveTextContent("已結案");
    const widths = within(chart).getAllByTestId("bar").map((bar) => (bar as HTMLElement).style.width);
    expect(widths).toEqual(["50%", "100%", "0%"]);
  });

  it("group_by 的 decimal 加總是字串：格式化顯示，長條照數值比例", async () => {
    renderDashboard(() =>
      ok({
        ...base,
        widgets: [
          {
            code: "hours_by_cat",
            type: "group_by",
            title: "各分類工時",
            entity: "work_request",
            group_by: "category",
            aggregate: "sum",
            field: "estimated_hours",
            groups: [{ key: "report", label: "報表需求", value: "2500.5" }],
          },
        ],
      }),
    );
    const chart = await screen.findByRole("region", { name: "各分類工時" });
    expect(chart).toHaveTextContent("2,500.5");
  });

  it("沒有資料：計數與加總顯示 0，分組顯示沒有資料", async () => {
    renderDashboard(() =>
      ok({
        ...base,
        widgets: [
          { code: "total", type: "count", title: "需求總數", entity: "work_request", value: 0 },
          { code: "hours", type: "sum", title: "預估工時合計", entity: "work_request", field: "estimated_hours", value: "0.0" },
          { code: "by_state", type: "group_by", title: "各狀態件數", entity: "work_request", group_by: "state", aggregate: "count", field: null, groups: [] },
        ],
      }),
    );
    expect(await screen.findByTestId("widget-total")).toHaveTextContent("0");
    expect(screen.getByTestId("widget-hours")).toHaveTextContent("0.0");
    expect(within(screen.getByRole("region", { name: "各狀態件數" })).getByText("目前沒有資料")).toBeInTheDocument();
  });

  it("載入失敗：顯示錯誤", async () => {
    renderDashboard(() => jsonResponse(apiFail("FORBIDDEN", "你沒有權限看這個 Dashboard"), 403));
    expect(await screen.findByRole("alert")).toHaveTextContent("你沒有權限看這個 Dashboard");
  });
});
