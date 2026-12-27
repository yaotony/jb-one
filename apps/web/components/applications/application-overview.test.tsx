import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { makeApplication } from "@/test/application-fixtures";

import { ApplicationOverview } from "./application-overview";

vi.mock("next/navigation", () => ({ usePathname: () => "/applications/a-1" }));

describe("ApplicationOverview：正式環境卡", () => {
  it("已發布：顯示正式版本、部署狀態、最後部署時間與首次發布時間；狀態為「已發布」", () => {
    render(
      <ApplicationOverview
        onUpdated={vi.fn()}
        application={makeApplication({
          status: "published",
          current_version_id: "v-3",
          current_version: 3,
          published_at: "2026-12-20T02:00:00Z",
          production_environment_status: "succeeded",
          production_deployed_at: "2026-12-26T03:00:00Z",
        })}
      />,
    );
    const card = screen.getByRole("region", { name: "正式環境" });
    expect(card).toHaveTextContent("v3");
    expect(card).not.toHaveTextContent("尚未發布");
    expect(within(card).getByText("已部署")).toBeInTheDocument();
    expect(card).toHaveTextContent("2026-12-26");
    expect(card).toHaveTextContent("2026-12-20");
    expect(within(screen.getByRole("region", { name: "基本資料" })).getByText("已發布")).toBeInTheDocument();
  });

  it("尚未發布：版本顯示「尚未發布」，其餘為「—」", () => {
    render(<ApplicationOverview onUpdated={vi.fn()} application={makeApplication()} />);
    const card = screen.getByRole("region", { name: "正式環境" });
    expect(card).toHaveTextContent("尚未發布");
    expect(within(card).getAllByText("—")).toHaveLength(3);
  });

  it("正式環境最新一筆部署失敗：用部署狀態 badge 顯示", () => {
    render(
      <ApplicationOverview
        onUpdated={vi.fn()}
        application={makeApplication({ production_environment_status: "failed" })}
      />,
    );
    expect(within(screen.getByRole("region", { name: "正式環境" })).getByText("部署失敗")).toBeInTheDocument();
  });
});

describe("ApplicationOverview：測試、正式兩張環境卡（P5-f #78）", () => {
  it("兩張卡並排，欄位與樣式一致：版本、環境狀態、最後部署時間", () => {
    render(
      <ApplicationOverview
        onUpdated={vi.fn()}
        application={makeApplication({
          status: "published",
          current_version_id: "v-3",
          current_version: 3,
          published_at: "2026-12-20T02:00:00Z",
          production_environment_status: "succeeded",
          production_deployed_at: "2026-12-26T03:00:00Z",
          environments: {
            test: {
              version_id: "v-4",
              version: 4,
              last_deployment: { id: "d-t", status: "succeeded", completed_at: "2026-12-27T03:00:00Z" },
            },
            production: {
              version_id: "v-3",
              version: 3,
              published_at: "2026-12-20T02:00:00Z",
              last_deployment: { id: "d-p", status: "succeeded", triggered_by: "release", completed_at: "2026-12-26T03:00:00Z" },
            },
          },
          test_version: 4,
        })}
      />,
    );
    const test = screen.getByRole("region", { name: "測試環境" });
    const production = screen.getByRole("region", { name: "正式環境" });
    expect(test.parentElement).toBe(production.parentElement); // 同一個並排的容器
    expect(test).toHaveTextContent("v4");
    expect(test).toHaveTextContent("2026-12-27");
    expect(within(test).getByText("已部署")).toBeInTheDocument();
    expect(production).toHaveTextContent("v3");
    for (const card of [test, production]) {
      expect(within(card).getByText("最後部署時間")).toBeInTheDocument();
    }
    // 發布核准觸發的部署不另外標示來源
    expect(within(production).queryByText("最近部署來源")).not.toBeInTheDocument();
  });

  it("正式環境最近一筆是自動回復：標示部署來源", () => {
    render(
      <ApplicationOverview
        onUpdated={vi.fn()}
        application={makeApplication({
          status: "published",
          current_version_id: "v-3",
          current_version: 3,
          production_environment_status: "succeeded",
          environments: {
            test: null,
            production: {
              version_id: "v-3",
              version: 3,
              published_at: "2026-12-20T02:00:00Z",
              last_deployment: { id: "d-p", status: "succeeded", triggered_by: "auto_rollback", completed_at: "2026-12-26T03:00:00Z" },
            },
          },
        })}
      />,
    );
    const production = screen.getByRole("region", { name: "正式環境" });
    expect(production).toHaveTextContent("最近部署來源");
    expect(production).toHaveTextContent("自動回復");
  });
});
