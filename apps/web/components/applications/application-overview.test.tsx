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
