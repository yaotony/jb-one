import type { AgentTask, AutomationDraftRef, FlowData } from "@jb-one/shared-types";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { flow as makeFlow } from "@/test/automation-fixtures";
import { jsonResponse } from "@/test/helpers";
import { clientOptions, errorBody, ok } from "@/test/project-fixtures";
import { makeTask } from "@/test/workspace-fixtures";
import { AutomationDrafts } from "./automation-drafts";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

const draft = (over: Partial<AutomationDraftRef> = {}): AutomationDraftRef => ({
  id: "f-1",
  key: "overdue_reminder",
  name: "簽核逾期提醒",
  trigger_event_type: "schedule.tick",
  trigger_label: "排程",
  cron: "0 8 * * 1",
  summary: "每週一早上寄出逾期簽核清單",
  manual_inputs: [{ item: "收件人 Email 清單", reason: "需求沒有指定" }],
  connections: [],
  version: 1,
  change: "created",
  status: "draft",
  ...over,
});

/** 測試用任務樹：在父任務下加一個 automation（A08）子任務。 */
const taskWith = (stage: Record<string, unknown>) => {
  const base = makeTask({ id: "t-1", status: "running" }, { status: "succeeded" });
  const template = base.children[0]!;
  const child = {
    ...template,
    id: "t-1-automation",
    agent_code: "A08",
    task_type: "automation",
    stage: "automation",
    name: "自動化流程",
    order_index: base.children.length,
    ...stage,
  } as AgentTask;
  return { ...base, children: [...base.children, child] };
};

const succeeded = (flows: AutomationDraftRef[]) =>
  taskWith({ status: "succeeded", result: { summary: "產生 1 條流程", flows, manual_inputs: [] } });

interface Call {
  method: string;
  path: string;
  body: unknown;
}

/** 假後端：列表回 `live`，confirm 依 `confirm` 回應。 */
function setup(
  task: ReturnType<typeof taskWith>,
  live: FlowData[],
  confirm: (body: { connections?: Record<string, string> }, calls: Call[]) => Response = () =>
    jsonResponse(ok(makeFlow({ status: "active", active_version: 1 }))),
) {
  const calls: Call[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input));
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, path: url.pathname, body });
    if (url.pathname === "/api/v1/automation-flows" && method === "GET") {
      return jsonResponse({ success: true, data: live, meta: { page: 1, page_size: 100, total: live.length } });
    }
    if (url.pathname === "/api/v1/automation-flows/f-1/confirm" && method === "POST") return confirm(body, calls);
    return jsonResponse(errorBody("NOT_FOUND", "找不到"), 404);
  }) as unknown as typeof fetch;
  render(<AutomationDrafts task={task} projectId="p-1" clientOptions={clientOptions(fetchImpl)} />);
  return { calls };
}

describe("工作區：自動化流程草稿（#72）", () => {
  it("skipped：顯示略過說明", () => {
    setup(taskWith({ status: "skipped", result: { summary: "需求沒有通知或排程，略過自動化流程", stage_status: "skipped" } }), []);
    expect(screen.getByTestId("automation-skipped")).toHaveTextContent("需求沒有通知或排程，略過自動化流程");
    expect(screen.queryByTestId("automation-drafts")).toBeNull();
  });

  it("其他狀態不顯示", () => {
    setup(taskWith({ status: "running" }), []);
    expect(screen.queryByTestId("automation-drafts")).toBeNull();
    expect(screen.queryByTestId("automation-skipped")).toBeNull();
  });

  it("列出流程：名稱、觸發與排程、摘要、需人工提供、狀態與查看連結", async () => {
    setup(succeeded([draft()]), [makeFlow({ id: "f-1", status: "draft", can_manage: true })]);
    const row = await screen.findByTestId("automation-flow-f-1");
    expect(row).toHaveTextContent("簽核逾期提醒");
    expect(row).toHaveTextContent("觸發：排程 排程 0 8 * * 1");
    expect(row).toHaveTextContent("每週一早上寄出逾期簽核清單");
    expect(row).toHaveTextContent("收件人 Email 清單（需求沒有指定）");
    expect(row).toHaveTextContent("草稿");
    expect(screen.getByRole("link", { name: "查看流程" })).toHaveAttribute("href", "/automation/flows/f-1");
  });

  it("確認啟用成功：狀態變啟用中、按鈕消失", async () => {
    const { calls } = setup(succeeded([draft()]), [makeFlow({ id: "f-1", status: "draft", can_manage: true })]);
    await userEvent.click(await screen.findByRole("button", { name: "確認啟用" }));
    await waitFor(() => expect(screen.getByTestId("automation-flow-f-1")).toHaveTextContent("啟用中"));
    expect(screen.queryByRole("button", { name: "確認啟用" })).toBeNull();
    expect(calls.find((c) => c.path.endsWith("/confirm"))?.body).toEqual({});
  });

  it("啟用中但有新版本：顯示「有新版本待啟用」與「啟用新版本」", async () => {
    setup(succeeded([draft({ status: "active" })]), [
      makeFlow({ id: "f-1", status: "active", active_version: 1, current_version: 2, can_manage: true }),
    ]);
    expect(await screen.findByRole("button", { name: "啟用新版本" })).toBeInTheDocument();
    expect(screen.getByTestId("automation-flow-f-1")).toHaveTextContent("有新版本待啟用");
  });

  it("409 需要連線、有一個候選：出現下拉，綁定並啟用送出 connections", async () => {
    let first = true;
    const { calls } = setup(
      succeeded([draft({ connections: [{ key: "mail", type: "smtp", purpose: "寄逾期提醒信" }] })]),
      [makeFlow({ id: "f-1", status: "draft", can_manage: true })],
      () => {
        if (first) {
          first = false;
          return jsonResponse(
            {
              success: false,
              error: {
                code: "AUTOMATION_CONNECTION_REQUIRED",
                message: "需要綁定連線",
                details: [{ key: "mail", type: "smtp", purpose: "寄逾期提醒信", candidates: [{ id: "ic-1", name: "公司 SMTP" }] }],
              },
            },
            409,
          );
        }
        return jsonResponse(ok(makeFlow({ status: "active", active_version: 1 })));
      },
    );
    await userEvent.click(await screen.findByRole("button", { name: "確認啟用" }));
    const select = await screen.findByRole("combobox", { name: "寄逾期提醒信的連線" });
    expect(select).toHaveValue("ic-1");
    expect(screen.getByTestId("automation-connections-f-1")).toHaveTextContent("SMTP 寄信");
    await userEvent.click(screen.getByRole("button", { name: "綁定並啟用" }));
    await waitFor(() => expect(screen.getByTestId("automation-flow-f-1")).toHaveTextContent("啟用中"));
    const confirms = calls.filter((c) => c.path.endsWith("/confirm"));
    expect(confirms[1]?.body).toEqual({ connections: { mail: "ic-1" } });
  });

  it("409 需要連線、沒有候選：提示請 IT Admin 建立", async () => {
    setup(
      succeeded([draft()]),
      [makeFlow({ id: "f-1", status: "draft", can_manage: true })],
      () =>
        jsonResponse(
          {
            success: false,
            error: {
              code: "AUTOMATION_CONNECTION_REQUIRED",
              message: "需要綁定連線",
              details: [{ key: "teams", type: "teams_webhook", purpose: "通知 Teams 頻道", candidates: [] }],
            },
          },
          409,
        ),
    );
    await userEvent.click(await screen.findByRole("button", { name: "確認啟用" }));
    const box = await screen.findByTestId("automation-connections-f-1");
    expect(box).toHaveTextContent("沒有可用的 Teams Webhook 連線：請 IT Admin 到「自動化中心 › API 整合」建立，並把這個專案加入允許清單");
    expect(screen.getByRole("link", { name: "前往 API 整合" })).toHaveAttribute("href", "/automation/integrations");
    expect(screen.queryByRole("button", { name: "綁定並啟用" })).toBeNull();
  });

  it("其他錯誤：顯示後端訊息", async () => {
    setup(succeeded([draft()]), [makeFlow({ id: "f-1", status: "draft", can_manage: true })], () =>
      jsonResponse(errorBody("N8N_SYNC_FAILED", "推送到 n8n 失敗"), 502),
    );
    await userEvent.click(await screen.findByRole("button", { name: "確認啟用" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("推送到 n8n 失敗");
  });

  it("can_manage=false：不顯示按鈕", async () => {
    setup(succeeded([draft()]), [makeFlow({ id: "f-1", status: "draft", can_manage: false })]);
    await screen.findByTestId("automation-flow-f-1");
    await waitFor(() => expect(screen.queryByRole("button", { name: "確認啟用" })).toBeNull());
    expect(screen.queryByRole("button")).toBeNull();
  });
});
