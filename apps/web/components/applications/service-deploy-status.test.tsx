import type { DeploymentDetail } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { mockApi, ok } from "@/test/admin-helpers";
import { makeDeployment } from "@/test/application-fixtures";
import { makeService } from "@/test/code-service-fixtures";

import { CodeServicesTab } from "./code-services-tab";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/application" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const page = (total: number) => ({ page: 1, page_size: 20, total });

function detail(over: Partial<DeploymentDetail> = {}): DeploymentDetail {
  return {
    ...makeDeployment({ id: "dep-ok", version: 2 }),
    application_id: "a-1",
    plan: {
      services: {
        leave_api: {
          kind: "api",
          image_digest: "sha256:abc",
          base_url: "http://jb-one-svc-1a2b3c4d5e6f708192:8000",
          port: 8000,
          health_path: "/healthz",
          status: "healthy",
          detail: "HTTP 200",
        },
        leave_page: {
          kind: "page",
          image_digest: "sha256:def",
          base_url: "http://jb-one-svc-ffeeddccbbaa998877:8080",
          port: 8080,
          health_path: "/",
          status: "unhealthy",
          detail: "HTTP 502",
        },
      },
    },
    log: [],
    ...over,
  };
}

const services = () => [
  makeService(),
  makeService({ id: "s-2", name: "leave_page", kind: "page", purpose: "請假頁面" }),
  makeService({ id: "s-3", name: "report_api", purpose: "報表 API" }),
];

describe("程式碼服務分頁：服務狀態、預覽路徑與部署狀態", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    permissions = [];
  });

  it("每個服務顯示測試環境狀態與代理預覽路徑；沒部署過的服務顯示「尚未部署」", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/services": () => ok(services()),
      "GET /api/v1/applications/a-1/deployments": () => ok([makeDeployment({ id: "dep-ok", version: 2 })], page(1)),
      "GET /api/v1/deployments/dep-ok": () => ok(detail()),
    });
    render(<CodeServicesTab applicationId="a-1" applicationCode="leave" />);

    const api = (await screen.findByRole("button", { name: "leave_api" })).closest("tr")!;
    expect(await within(api).findByText("運作中")).toBeInTheDocument();
    expect(within(api).getByText("/api/v1/apps/leave/svc/leave_api/")).toBeInTheDocument();

    const page_ = screen.getByRole("button", { name: "leave_page" }).closest("tr")!;
    expect(within(page_).getByText("健康檢查失敗")).toBeInTheDocument();
    expect(within(page_).getByText("/api/v1/apps/leave/svc/leave_page/")).toBeInTheDocument();

    const report = screen.getByRole("button", { name: "report_api" }).closest("tr")!;
    expect(within(report).getByText("尚未部署")).toBeInTheDocument();
    expect(within(report).queryByText(/\/api\/v1\/apps\/leave\/svc\/report_api\//)).not.toBeInTheDocument();

    // 內部網路位址不當成網址顯示給使用者
    expect(document.body.textContent).not.toContain("jb-one-svc-");
    expect(screen.getByText(/沒有提供預覽網址端點/)).toBeInTheDocument();

    const section = screen.getByRole("region", { name: "測試環境部署" });
    expect(section).toHaveTextContent("v2");
    expect(section).toHaveTextContent("已部署");
  });

  it("最新部署在等憑證：顯示「等待憑證」與缺少的名稱；有權限者可前往憑證設定", async () => {
    permissions = ["app_secrets.manage"];
    const onOpenSecrets = vi.fn();
    mockApi({
      "GET /api/v1/applications/a-1/services": () => ok(services()),
      "GET /api/v1/applications/a-1/deployments": () =>
        ok(
          [makeDeployment({ id: "dep-w", version: 3, status: "waiting_secrets" }), makeDeployment({ id: "dep-ok", version: 2 })],
          page(2),
        ),
      "GET /api/v1/deployments/dep-ok": () => ok(detail()),
      "GET /api/v1/deployments/dep-w": () =>
        ok(
          detail({
            id: "dep-w",
            version: 3,
            status: "waiting_secrets",
            plan: {},
            log: [
              {
                at: "2026-12-21T03:00:00Z",
                level: "warning",
                event: "waiting_secrets",
                message: "缺少憑證",
                missing_secrets: ["SMTP_PASSWORD", "LDAP_BIND_PASSWORD"],
              },
            ],
          }),
        ),
    });
    const u = userEvent.setup();
    render(<CodeServicesTab applicationId="a-1" applicationCode="leave" onOpenSecrets={onOpenSecrets} />);

    const section = await screen.findByRole("region", { name: "測試環境部署" });
    expect(await within(section).findByText("等待憑證")).toBeInTheDocument();
    expect(section).toHaveTextContent("v3");
    expect(section).toHaveTextContent("缺少憑證：SMTP_PASSWORD、LDAP_BIND_PASSWORD");
    // 目前在跑的是上一個成功的版本，服務狀態仍來自它
    const api = screen.getByRole("button", { name: "leave_api" }).closest("tr")!;
    expect(within(api).getByText("運作中")).toBeInTheDocument();

    await u.click(within(section).getByRole("button", { name: "前往憑證設定" }));
    expect(onOpenSecrets).toHaveBeenCalledTimes(1);
  });

  it("沒有 app_secrets.manage 的人看到等待憑證時，改為請通知 IT Admin（沒有連結）", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/services": () => ok(services()),
      "GET /api/v1/applications/a-1/deployments": () => ok([makeDeployment({ id: "dep-w", version: 3, status: "waiting_secrets" })], page(1)),
      "GET /api/v1/deployments/dep-w": () => ok(detail({ id: "dep-w", plan: {}, status: "waiting_secrets" })),
    });
    render(<CodeServicesTab applicationId="a-1" applicationCode="leave" onOpenSecrets={() => {}} />);
    const section = await screen.findByRole("region", { name: "測試環境部署" });
    expect(section).toHaveTextContent("等待憑證");
    expect(section).toHaveTextContent("請通知 IT Admin 設定");
    expect(within(section).queryByRole("button", { name: "前往憑證設定" })).not.toBeInTheDocument();
  });

  it("部署狀態載入失敗不影響服務列表，只顯示一行說明", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/services": () => ok(services()),
      "GET /api/v1/applications/a-1/deployments": () => new Response(JSON.stringify({ success: false, error: { code: "FORBIDDEN", message: "沒有權限", details: [] } }), { status: 403, headers: { "Content-Type": "application/json" } }),
    });
    render(<CodeServicesTab applicationId="a-1" applicationCode="leave" />);
    expect(await screen.findByRole("button", { name: "leave_api" })).toBeInTheDocument();
    expect(await screen.findByText(/無法載入測試環境的部署狀態/)).toBeInTheDocument();
    expect(screen.getAllByText("尚未部署").length).toBeGreaterThan(0);
  });
});
