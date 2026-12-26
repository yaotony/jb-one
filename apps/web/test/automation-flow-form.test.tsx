import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { FlowCreateForm, FlowEditForm } from "@/components/automation/flow-form";

import { fail, mockApi, ok } from "./admin-helpers";
import { flow, project } from "./automation-fixtures";

const push = vi.fn();
vi.mock("next/navigation", () => ({ usePathname: () => "/automation/flows/new", useRouter: () => ({ push }) }));
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions: ["automation.read"] }, signOut: async () => {} }),
}));

const DEFINITION = JSON.stringify({
  nodes: [{ name: "收事件", type: "n8n-nodes-base.webhook" }],
  connections: {},
});

async function fillBasics(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText("名稱"), "確認通知");
}

const setDefinition = (value: string) =>
  fireEvent.change(screen.getByLabelText("流程定義（n8n workflow JSON）"), { target: { value } });

describe("新增流程表單", () => {
  beforeEach(() => push.mockReset());

  it("JSON 格式錯誤：顯示錯誤且不送出", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({ "GET /api/v1/projects": () => ok([project()]) });
    render(<FlowCreateForm />);
    await fillBasics(user);
    setDefinition("{ nodes: ");
    await user.click(screen.getByRole("button", { name: "建立流程" }));
    expect(await screen.findByText(/^JSON 格式錯誤：/)).toBeInTheDocument();
    expect(calls.some((call) => call.method === "POST")).toBe(false);
  });

  it("422 節點不在白名單：逐行列出", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/projects": () => ok([project()]),
      "POST /api/v1/projects/p-1/automation-flows": () =>
        fail(422, "AUTOMATION_NODE_NOT_ALLOWED", "流程含有不在允許清單的節點", [
          { name: "跑指令", type: "n8n-nodes-base.executeCommand" },
          { name: "打 API", type: "n8n-nodes-base.httpRequest" },
        ]),
    });
    render(<FlowCreateForm />);
    await fillBasics(user);
    setDefinition(DEFINITION);
    await user.click(screen.getByRole("button", { name: "建立流程" }));
    expect(await screen.findByText("流程含有不在允許清單的節點")).toBeInTheDocument();
    expect(screen.getByText("節點「跑指令」（n8n-nodes-base.executeCommand）不在允許清單")).toBeInTheDocument();
    expect(screen.getByText("節點「打 API」（n8n-nodes-base.httpRequest）不在允許清單")).toBeInTheDocument();
  });

  it("422 定義格式錯誤：顯示訊息與 details", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/projects": () => ok([project()]),
      "POST /api/v1/projects/p-1/automation-flows": () =>
        fail(422, "AUTOMATION_DEFINITION_INVALID", "需要剛好一個觸發節點（Webhook 或平台事件觸發）", [
          { index: null, problem: "目前有 0 個觸發節點" },
        ]),
    });
    render(<FlowCreateForm />);
    await fillBasics(user);
    setDefinition(DEFINITION);
    await user.click(screen.getByRole("button", { name: "建立流程" }));
    expect(await screen.findByText("需要剛好一個觸發節點（Webhook 或平台事件觸發）")).toBeInTheDocument();
    expect(screen.getByText("目前有 0 個觸發節點")).toBeInTheDocument();
  });

  it("排程觸發顯示 cron 欄位與人話；成功後導到詳情", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/projects": () => ok([project({ id: "p-x", can_write: false }), project()]),
      "POST /api/v1/projects/p-1/automation-flows": () => ok(flow({ id: "f-9" }), {}, 201),
    });
    render(<FlowCreateForm />);
    await fillBasics(user);
    // 不能寫入的專案不在選項裡
    expect(screen.getByLabelText("專案").querySelectorAll("option")).toHaveLength(1);
    await user.selectOptions(screen.getByLabelText("觸發事件"), "schedule.tick");
    await user.type(screen.getByLabelText(/^cron/), "0 9 * * 1-5");
    expect(screen.getByText("每週一至週五 09:00")).toBeInTheDocument();
    setDefinition(DEFINITION);
    await user.click(screen.getByRole("button", { name: "建立流程" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/automation/flows/f-9"));
    const body = JSON.parse(calls.find((call) => call.method === "POST")!.body!);
    expect(body).toMatchObject({ name: "確認通知", trigger_event_type: "schedule.tick", cron: "0 9 * * 1-5" });
    expect(body.definition.nodes[0].name).toBe("收事件");
  });

  it("沒有可以建立流程的專案時說明原因", async () => {
    mockApi({ "GET /api/v1/projects": () => ok([project({ can_write: false })]) });
    render(<FlowCreateForm />);
    expect(await screen.findByText("沒有可以建立流程的專案")).toBeInTheDocument();
  });
});

describe("編輯流程表單", () => {
  it("只送有變更的欄位", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/automation-flows/f-1": () => ok(flow()),
      "PATCH /api/v1/automation-flows/f-1": () => ok(flow({ name: "新名稱" })),
    });
    render(<FlowEditForm flowId="f-1" />);
    const name = await screen.findByLabelText("名稱");
    await user.clear(name);
    await user.type(name, "新名稱");
    await user.click(screen.getByRole("button", { name: "儲存" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/automation/flows/f-1"));
    expect(JSON.parse(calls.find((call) => call.method === "PATCH")!.body!)).toEqual({ name: "新名稱" });
    expect(screen.queryByLabelText("流程定義（n8n workflow JSON）")).not.toBeInTheDocument();
  });
});
