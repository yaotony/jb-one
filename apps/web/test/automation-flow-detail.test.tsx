import type { FlowData, RunData } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { FlowDetail } from "@/components/automation/flow-detail";

import { fail, mockApi, ok } from "./admin-helpers";
import { flow, run, version } from "./automation-fixtures";

const push = vi.fn();
vi.mock("next/navigation", () => ({ usePathname: () => "/automation/flows/f-1", useRouter: () => ({ push }) }));
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions: ["automation.read"] }, signOut: async () => {} }),
}));

function routes(data: FlowData, runs: RunData[] = [], extra: Record<string, () => Response> = {}) {
  return {
    "GET /api/v1/automation-flows/f-1": () => ok(data),
    "GET /api/v1/automation-flows/f-1/versions": () =>
      ok([version({ version: 2, id: "v-2" }), version()].slice(2 - data.current_version)),
    "GET /api/v1/automation-flows/f-1/runs": () => ok(runs, { total: runs.length }),
    ...extra,
  };
}

const actions = () => screen.queryByLabelText("流程操作");

describe("流程詳情", () => {
  it("草稿：啟用、編輯、刪除；沒有停用", async () => {
    mockApi(routes(flow()));
    render(<FlowDetail flowId="f-1" />);
    await screen.findByRole("heading", { name: /確認通知/ });
    const bar = actions()!;
    expect(within(bar).getByRole("button", { name: "啟用" })).toBeInTheDocument();
    expect(within(bar).getByRole("link", { name: "編輯基本資料" })).toHaveAttribute("href", "/automation/flows/f-1/edit");
    expect(within(bar).getByRole("button", { name: "刪除" })).toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "停用" })).not.toBeInTheDocument();
  });

  it("啟用中且有新版本：停用＋重新啟用（套用 v2），沒有刪除", async () => {
    mockApi(routes(flow({ status: "active", current_version: 2, active_version: 1, n8n_workflow_id: "wf1" })));
    render(<FlowDetail flowId="f-1" />);
    await screen.findByRole("heading", { name: /確認通知/ });
    const bar = actions()!;
    expect(within(bar).getByRole("button", { name: "停用" })).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "重新啟用（套用 v2）" })).toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "啟用" })).not.toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "刪除" })).not.toBeInTheDocument();
    const v1 = await screen.findByTestId("version-1");
    expect(v1).toHaveTextContent("目前啟用");
    expect(screen.getByTestId("version-2")).not.toHaveTextContent("目前啟用");
  });

  it("已停用：啟用與刪除", async () => {
    mockApi(routes(flow({ status: "disabled", active_version: 1 })));
    render(<FlowDetail flowId="f-1" />);
    await screen.findByRole("heading", { name: /確認通知/ });
    expect(within(actions()!).getByRole("button", { name: "啟用" })).toBeInTheDocument();
    expect(within(actions()!).getByRole("button", { name: "刪除" })).toBeInTheDocument();
  });

  it("沒有 can_manage：沒有任何操作按鈕、沒有重跑與新版本", async () => {
    mockApi(
      routes(flow({ status: "active", active_version: 1, can_manage: false }), [run({ status: "failed", error: "x" })]),
    );
    render(<FlowDetail flowId="f-1" />);
    await screen.findByRole("heading", { name: /確認通知/ });
    expect(actions()).not.toBeInTheDocument();
    await screen.findByTestId("run-r-1");
    expect(screen.queryByRole("button", { name: "重跑" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "儲存為新版本" })).not.toBeInTheDocument();
  });

  it("重跑只出現在失敗的列；按下後重新載入", async () => {
    const user = userEvent.setup();
    const runs = [
      run({ id: "r-ok" }),
      run({ id: "r-bad", status: "failed", error: "寄信失敗", n8n_execution_id: "102" }),
    ];
    const { calls } = mockApi(
      routes(flow({ status: "active", active_version: 1 }), runs, {
        "POST /api/v1/automation/runs/r-bad/rerun": () => ok(run({ id: "r-new", status: "queued" }), {}, 201),
      }),
    );
    render(<FlowDetail flowId="f-1" />);
    const bad = await screen.findByTestId("run-r-bad");
    expect(bad).toHaveTextContent("寄信失敗");
    expect(within(screen.getByTestId("run-r-ok")).queryByRole("button", { name: "重跑" })).not.toBeInTheDocument();
    await user.click(within(bad).getByRole("button", { name: "重跑" }));
    await waitFor(() =>
      expect(calls.filter((call) => call.key === "GET /api/v1/automation-flows/f-1/runs")).toHaveLength(2),
    );
  });

  it("流程未啟用時失敗列也沒有重跑", async () => {
    mockApi(routes(flow({ status: "disabled", active_version: 1 }), [run({ status: "failed" })]));
    render(<FlowDetail flowId="f-1" />);
    await screen.findByTestId("run-r-1");
    expect(screen.queryByRole("button", { name: "重跑" })).not.toBeInTheDocument();
  });

  it("啟用失敗（502）直接顯示後端訊息，狀態不變", async () => {
    const user = userEvent.setup();
    mockApi(
      routes(flow(), [], {
        "POST /api/v1/automation-flows/f-1/activate": () =>
          fail(502, "N8N_SYNC_FAILED", "n8n 同步失敗：n8n 回應 HTTP 500：boom"),
      }),
    );
    render(<FlowDetail flowId="f-1" />);
    await user.click(await screen.findByRole("button", { name: "啟用" }));
    expect(await screen.findByText("n8n 同步失敗：n8n 回應 HTTP 500：boom")).toBeInTheDocument();
    expect(screen.getByText("草稿")).toBeInTheDocument();
  });

  it("停用時 n8n 沒同步：顯示警告", async () => {
    const user = userEvent.setup();
    mockApi(
      routes(flow({ status: "active", active_version: 1 }), [], {
        "POST /api/v1/automation-flows/f-1/deactivate": () =>
          ok(flow({ status: "disabled", active_version: 1 }), { n8n_synced: false, n8n_error: "N8N_API_KEY 未設定" }),
      }),
    );
    render(<FlowDetail flowId="f-1" />);
    await user.click(await screen.findByRole("button", { name: "停用" }));
    expect(await screen.findByText(/n8n 沒有同步停用（N8N_API_KEY 未設定）/)).toBeInTheDocument();
    expect(screen.getByText("已停用")).toBeInTheDocument();
  });

  it("檢視某一版的定義（唯讀）", async () => {
    const user = userEvent.setup();
    mockApi(
      routes(flow({ status: "active", active_version: 1 }), [], {
        "GET /api/v1/automation-flows/f-1/versions/1": () =>
          ok({ ...version(), definition: { nodes: [{ name: "收事件", type: "n8n-nodes-base.webhook" }], connections: {} } }),
      }),
    );
    render(<FlowDetail flowId="f-1" />);
    await user.click(await screen.findByRole("button", { name: "檢視 v1" }));
    const pre = await screen.findByLabelText("v1 定義");
    expect(pre.tagName).toBe("PRE");
    expect(pre).toHaveTextContent("收事件");
    expect(screen.getByRole("heading", { name: /v1 的定義（唯讀）：目前啟用/ })).toBeInTheDocument();
  });

  it("刪除要先在頁面內確認", async () => {
    const user = userEvent.setup();
    mockApi(
      routes(flow(), [], {
        "DELETE /api/v1/automation-flows/f-1": () => ok({ message: "已刪除自動化流程" }),
      }),
    );
    render(<FlowDetail flowId="f-1" />);
    await user.click(await screen.findByRole("button", { name: "刪除" }));
    const dialog = screen.getByRole("alertdialog", { name: "刪除「確認通知」？" });
    await user.click(within(dialog).getByRole("button", { name: "確定刪除" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/automation/flows"));
  });
});
