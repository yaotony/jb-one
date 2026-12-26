import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import SettingsRoute from "@/app/ops/settings/page";
import { IncidentDetail } from "@/components/ops/incident-detail";

import { fail, mockApi, ok } from "./admin-helpers";
import {
  ME_ID,
  diagnosis,
  incidentDetail,
  incidentEvent,
  opsSettings,
  remediationAction,
} from "./ops-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/ops/settings" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: ME_ID, permissions }, signOut: async () => {} }),
}));

const IT_ADMIN = ["ops.overview.read", "ops.incidents.read", "ops.incidents.manage", "ops.rules.manage", "ops.settings.manage"];
const AUDITOR = ["ops.overview.read", "ops.incidents.read"];

const MAINT_ON = { agent_enabled: true, auto_remediation_enabled: true };

function backend(detail = incidentDetail({ status: "acknowledged" }), events = [incidentEvent({ id: 1 })]) {
  return {
    "GET /api/v1/ops/incidents/inc-1": () => ok(detail),
    "GET /api/v1/ops/incidents/inc-1/events": () => ok(events),
    "GET /api/v1/ops/incidents/inc-1/actions": () => ok([remediationAction({ triggered_by: "agent" })]),
    "POST /api/v1/ops/events/ticket": () => ok({ ticket: "tk-1", expires_in: 60 }),
  };
}

const buttons = () =>
  within(screen.getByRole("region", { name: "處置動作" }))
    .getAllByRole("button")
    .map((b) => b.textContent);

describe("異常詳情：診斷結論卡片", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  it("completed：分類、信心、摘要、根因、影響、證據、決定、建議處置與步驟、已執行動作、診斷任務連結", async () => {
    const d = diagnosis({
      decision: "manual",
      recommended_actions: [
        { action_code: "rerun_task", target: "task-9", reason: "任務卡住", manual_steps: [] },
        { action_code: null, target: null, reason: "需要人工確認憑證", manual_steps: ["登入主機", "更新憑證"] },
      ],
      executed_actions: [
        {
          remediation_id: "rem-1",
          action_code: "purge_expired_queue",
          target: "agents",
          status: "succeeded",
          triggered_by: "agent",
          summary: "清掉 120 筆",
          finished_at: "2026-12-25T01:45:00Z",
        },
      ],
    });
    mockApi(backend(incidentDetail({ status: "acknowledged", diagnosis: d, maintenance: MAINT_ON })));
    render(<IncidentDetail incidentId="inc-1" />);

    const card = within(await screen.findByTestId("diagnosis"));
    expect(card.getByText("平台")).toBeInTheDocument();
    expect(card.getByText("82%")).toBeInTheDocument();
    expect(card.getByText("佇列堆積造成任務逾時")).toBeInTheDocument();
    expect(card.getByText("Worker 佇列卡住，訊息過期未清")).toBeInTheDocument();
    expect(card.getByText("AI 任務延遲，影響所有專案")).toBeInTheDocument();
    const evidence = card.getByRole("list", { name: "診斷證據" });
    expect(evidence).toHaveTextContent("日誌");
    expect(evidence).toHaveTextContent("worker 連續 5 次逾時");
    expect(card.getByText("建議人工處置")).toBeInTheDocument();
    const suggestions = card.getByRole("list", { name: "建議處置" });
    expect(suggestions).toHaveTextContent("重跑任務");
    expect(suggestions).toHaveTextContent("task-9");
    const steps = within(suggestions).getByRole("list", { name: "人工處置步驟" });
    expect(within(steps).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["登入主機", "更新憑證"]);
    const executed = card.getByRole("list", { name: "已執行的動作" });
    expect(executed).toHaveTextContent("成功");
    expect(executed).toHaveTextContent("清除過期佇列訊息");
    expect(executed).toHaveTextContent("Agent");
    expect(card.getByRole("link", { name: "查看診斷任務" })).toHaveAttribute("href", "/agents/tasks/task-diag-1");
    expect(card.queryByText("診斷未完成")).not.toBeInTheDocument();
  });

  it("needs_data 顯示原因；沒有診斷時不顯示卡片", async () => {
    mockApi(
      backend(
        incidentDetail({
          diagnosis: diagnosis({ decision: "needs_data", needs_data_reason: "需要看資料庫慢查詢紀錄", recommended_actions: [] }),
        }),
      ),
    );
    const first = render(<IncidentDetail incidentId="inc-1" />);
    expect(await screen.findByTestId("diagnosis")).toHaveTextContent("需要看實際資料：需要看資料庫慢查詢紀錄");
    first.unmount();

    mockApi(backend(incidentDetail({ diagnosis: null })));
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(screen.queryByTestId("diagnosis")).not.toBeInTheDocument();
  });

  it("incomplete：顯示診斷未完成與原因（沒有結論也不壞）", async () => {
    mockApi(
      backend(
        incidentDetail({
          diagnosis: diagnosis({ status: "incomplete", diagnosis: null, decision: null, incomplete_reason: "Token 預算用完", recommended_actions: [] }),
        }),
      ),
    );
    render(<IncidentDetail incidentId="inc-1" />);
    const card = within(await screen.findByTestId("diagnosis"));
    expect(card.getAllByText(/診斷未完成/).length).toBeGreaterThan(0);
    expect(card.getByRole("note")).toHaveTextContent("Token 預算用完");
  });

  it("auto_remediation = paused：顯示自動修復已暫停，只提供診斷", async () => {
    mockApi(backend(incidentDetail({ diagnosis: diagnosis({ auto_remediation: "paused" }) })));
    render(<IncidentDetail incidentId="inc-1" />);
    expect(await screen.findByText("自動修復已暫停，只提供診斷")).toBeInTheDocument();
  });

  it("時間軸：A12 新事件有人話描述", async () => {
    const events = [
      incidentEvent({ id: 1, type: "diagnosis", actor: "agent", payload: { kind: "diagnosis_requested", trigger: "user", note: "剛部署過" } }),
      incidentEvent({ id: 2, type: "diagnosis", actor: "agent", payload: { kind: "diagnosis_completed", category: "platform", summary: "佇列堆積", decision: "remediate", confidence: 0.8 } }),
      incidentEvent({ id: 3, type: "diagnosis", actor: "agent", payload: { kind: "diagnosis_incomplete", reason: "逾時" } }),
      incidentEvent({ id: 4, type: "verification", actor: "agent", payload: { kind: "precheck_passed", action_code: "rerun_task", target: "t-1", summary: "任務確實卡住" } }),
      incidentEvent({ id: 5, type: "action", actor: "agent", payload: { kind: "action_refused", action_code: "rerun_task", target: "t-1", reason: "超過每小時上限" } }),
      incidentEvent({ id: 6, type: "verification", actor: "agent", payload: { kind: "verification_failed", action_code: "rerun_task", target: "t-1", summary: "佇列仍堆積" } }),
    ];
    mockApi(backend(incidentDetail({ status: "acknowledged" }), events));
    render(<IncidentDetail incidentId="inc-1" />);
    const items = within(await screen.findByRole("list", { name: "異常時間軸" })).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("人員要求重新診斷：剛部署過");
    expect(items[1]).toHaveTextContent("診斷完成（分類：平台，決定：白名單修復，信心 80%）：佇列堆積");
    expect(items[2]).toHaveTextContent("診斷未完成：逾時");
    expect(items[3]).toHaveTextContent("動作前檢查通過（rerun_task → t-1）：任務確實卡住");
    expect(items[4]).toHaveTextContent("修復被拒絕（rerun_task → t-1）：超過每小時上限");
    expect(items[5]).toHaveTextContent("動作後驗證未通過");
  });

  it("修復紀錄簡表列出這筆異常的修復", async () => {
    mockApi(backend());
    render(<IncidentDetail incidentId="inc-1" />);
    const list = await screen.findByTestId("remediations");
    expect(list).toHaveTextContent("清除過期佇列訊息");
    expect(list).toHaveTextContent("Agent");
  });
});

describe("異常詳情：A12 處置按鈕", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  const withRecommendation = (over = {}) =>
    incidentDetail({ status: "acknowledged", diagnosis: diagnosis(), maintenance: MAINT_ON, ...over });

  it("acknowledged＋有建議動作＋A12 啟用：三個按鈕都在", async () => {
    mockApi(backend(withRecommendation()));
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).toEqual(["執行建議的修復", "交人工處理", "標記誤報", "指派給我", "重新診斷", "加備註"]);
  });

  it("diagnosing／auto_fixing 不顯示執行修復；已關閉也不顯示；沒有 auto_fixing 轉換也不顯示", async () => {
    mockApi(backend(withRecommendation({ status: "diagnosing", allowed_transitions: ["auto_fixing", "waiting_human"] })));
    const a = render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).not.toContain("執行建議的修復");
    a.unmount();

    mockApi(backend(withRecommendation({ status: "resolved", allowed_transitions: ["false_positive"], resolved_at: "2026-12-25T02:00:00Z" })));
    const b = render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).not.toContain("執行建議的修復");
    expect(buttons()).not.toContain("重新診斷");
    b.unmount();

    mockApi(backend(withRecommendation({ allowed_transitions: ["waiting_human"] })));
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).not.toContain("執行建議的修復");
    expect(buttons()).not.toContain("重新診斷");
  });

  it("只有人工處置建議（沒有 action_code）時不顯示執行修復", async () => {
    mockApi(
      backend(
        withRecommendation({
          diagnosis: diagnosis({ recommended_actions: [{ action_code: null, target: null, reason: "手動處理", manual_steps: ["a"] }] }),
        }),
      ),
    );
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).not.toContain("執行建議的修復");
  });

  it("A12 未啟用：沒有重新診斷，顯示未啟用提示", async () => {
    mockApi(backend(withRecommendation({ maintenance: { agent_enabled: false, auto_remediation_enabled: true } })));
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).not.toContain("重新診斷");
    expect(screen.getByText("Maintenance Agent 未啟用，沒有自動診斷")).toBeInTheDocument();
  });

  it("Auditor 沒有任何 A12 按鈕", async () => {
    permissions = [...AUDITOR];
    mockApi(backend(withRecommendation()));
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByTestId("diagnosis");
    expect(screen.queryByRole("button", { name: "執行建議的修復" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重新診斷" })).not.toBeInTheDocument();
  });

  it.each([
    ["succeeded", "修復完成，驗證通過"],
    ["verification_failed", "已執行但驗證沒通過，已交人工處理"],
    ["refused", "已拒絕：超過每小時上限或動作已停用，已交人工處理"],
    ["precheck_failed", "前置檢查沒通過，沒有執行"],
    ["failed", "執行失敗，已交人工處理"],
  ] as const)("執行建議的修復：送出第一個建議動作，status=%s 顯示結果訊息", async (status, message) => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      ...backend(withRecommendation()),
      "POST /api/v1/ops/incidents/inc-1/actions": () =>
        ok({ action: remediationAction({ status }), incident: incidentDetail({ status: "waiting_human" }) }),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "執行建議的修復" }));
    expect(await screen.findByRole("status")).toHaveTextContent(message);
    const call = calls.find((c) => c.key === "POST /api/v1/ops/incidents/inc-1/actions")!;
    expect(JSON.parse(call.body!)).toEqual({ action_code: "purge_expired_queue", target: "agents" });
  });

  it("執行修復失敗（HTTP 錯誤）顯示錯誤訊息", async () => {
    const user = userEvent.setup();
    mockApi({
      ...backend(withRecommendation()),
      "POST /api/v1/ops/incidents/inc-1/actions": () => fail(400, "VALIDATION_ERROR", "不在白名單"),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "執行建議的修復" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("不在白名單");
  });

  it("重新診斷：帶補充備註呼叫 diagnose，並顯示已送出", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      ...backend(withRecommendation()),
      "POST /api/v1/ops/incidents/inc-1/diagnose": () =>
        ok({ task_id: "task-2", incident: incidentDetail({ status: "diagnosing" }) }, {}, 202),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.type(await screen.findByLabelText("診斷補充備註（選填）"), "剛重啟過 worker");
    await user.click(screen.getByRole("button", { name: "重新診斷" }));
    expect(await screen.findByRole("status")).toHaveTextContent("已送出診斷");
    const call = calls.find((c) => c.key === "POST /api/v1/ops/incidents/inc-1/diagnose")!;
    expect(JSON.parse(call.body!)).toEqual({ note: "剛重啟過 worker" });
  });

  it("重新診斷回 409 顯示錯誤", async () => {
    const user = userEvent.setup();
    mockApi({
      ...backend(withRecommendation()),
      "POST /api/v1/ops/incidents/inc-1/diagnose": () => fail(409, "CONFLICT", "已在診斷中"),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "重新診斷" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("已在診斷中");
  });

  it("交人工處理：送出 escalate", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      ...backend(withRecommendation()),
      "POST /api/v1/ops/incidents/inc-1/escalate": () => ok(incidentDetail({ status: "waiting_human" })),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "交人工處理" }));
    await waitFor(() => expect(calls.some((c) => c.key === "POST /api/v1/ops/incidents/inc-1/escalate")).toBe(true));
  });
});

describe("維運設定頁 /ops/settings", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  it("載入：總開關、預設上限、白名單動作表、A12 狀態與 Agent 管理連結", async () => {
    mockApi({ "GET /api/v1/ops/settings": () => ok(opsSettings()) });
    render(<SettingsRoute />);
    expect(screen.getByRole("heading", { level: 1, name: "維運設定" })).toBeInTheDocument();

    expect(await screen.findByRole("switch", { name: "暫停自動修復" })).not.toBeChecked();
    expect(screen.getByLabelText("每小時上限預設")).toHaveValue(3);
    const table = screen.getByRole("table", { name: "白名單動作清單" });
    expect(within(table).getAllByRole("row")).toHaveLength(4);
    const purge = within(screen.getByTestId("action-purge_expired_queue"));
    expect(purge.getByText("purge_expired_queue")).toBeInTheDocument();
    expect(purge.getByText("佇列")).toBeInTheDocument();
    expect(purge.getByLabelText("清除過期佇列訊息 每小時上限")).toHaveValue(5);
    expect(within(screen.getByTestId("action-rerun_task")).getByLabelText("重跑任務 每小時上限")).toHaveValue(null);
    expect(screen.getByRole("switch", { name: "啟用 釋放附件暫存檔" })).not.toBeChecked();
    expect(screen.getByText(/白名單寫在程式碼，不能從這裡新增/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Agent 管理/ })).toHaveAttribute("href", "/agents");
    expect(screen.getByText("已啟用")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "儲存" })).toBeDisabled();
  });

  it("暫停自動修復要先確認；取消不變更；確認後儲存送出 auto_remediation_enabled=false", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/ops/settings": () => ok(opsSettings()),
      "PUT /api/v1/ops/settings": () => ok(opsSettings({ auto_remediation_enabled: false })),
    });
    render(<SettingsRoute />);
    const toggle = await screen.findByRole("switch", { name: "暫停自動修復" });

    await user.click(toggle);
    const bar = await screen.findByRole("alertdialog", { name: "確定暫停自動修復？" });
    expect(bar).toHaveTextContent("Agent 只診斷不動手，人工按的修復不受影響");
    await user.click(within(bar).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(toggle).not.toBeChecked();
    expect(screen.getByRole("button", { name: "儲存" })).toBeDisabled();

    await user.click(toggle);
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "暫停自動修復" }));
    expect(toggle).toBeChecked();
    await user.click(screen.getByRole("button", { name: "儲存" }));

    expect(await screen.findByRole("status")).toHaveTextContent("維運設定已儲存");
    const put = calls.find((c) => c.method === "PUT")!;
    expect(JSON.parse(put.body!)).toEqual({ auto_remediation_enabled: false });
    expect(screen.getByRole("switch", { name: "暫停自動修復" })).toBeChecked();
  });

  it("改預設上限、動作啟用與動作上限：只送有變的欄位；上限留白＝null", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      "GET /api/v1/ops/settings": () => ok(opsSettings()),
      "PUT /api/v1/ops/settings": () => ok(opsSettings({ hourly_limit_default: 6 })),
    });
    render(<SettingsRoute />);
    const def = await screen.findByLabelText("每小時上限預設");
    await user.clear(def);
    await user.type(def, "6");
    await user.click(screen.getByRole("switch", { name: "啟用 釋放附件暫存檔" }));
    await user.clear(screen.getByLabelText("清除過期佇列訊息 每小時上限"));
    await user.type(screen.getByLabelText("重跑任務 每小時上限"), "2");
    await user.click(screen.getByRole("button", { name: "儲存" }));

    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === "PUT")!.body!)).toEqual({
      hourly_limit_default: 6,
      actions: {
        release_temp_attachments: { enabled: true },
        purge_expired_queue: { hourly_limit: null },
        rerun_task: { hourly_limit: 2 },
      },
    });
  });

  it("上限超出 1～20 不送出並提示", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({ "GET /api/v1/ops/settings": () => ok(opsSettings()) });
    render(<SettingsRoute />);
    const def = await screen.findByLabelText("每小時上限預設");
    await user.clear(def);
    await user.type(def, "21");
    await user.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("1～20");
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("儲存失敗顯示後端訊息", async () => {
    const user = userEvent.setup();
    mockApi({
      "GET /api/v1/ops/settings": () => ok(opsSettings()),
      "PUT /api/v1/ops/settings": () => fail(422, "VALIDATION_ERROR", "上限不合法"),
    });
    render(<SettingsRoute />);
    await user.click(await screen.findByRole("switch", { name: "啟用 重跑任務" }));
    await user.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("上限不合法");
  });

  it("沒有 ops.settings.manage：顯示無權限狀態，也不打 API", async () => {
    permissions = [...AUDITOR];
    const { calls } = mockApi({});
    render(<SettingsRoute />);
    expect(await screen.findByText("沒有權限檢視維運設定")).toBeInTheDocument();
    expect(calls).toHaveLength(0);
    expect(screen.queryByRole("link", { name: "維運設定" })).not.toBeInTheDocument();
  });

  it("OpsTabs 有維運設定分頁", async () => {
    mockApi({ "GET /api/v1/ops/settings": () => ok(opsSettings()) });
    render(<SettingsRoute />);
    expect(await screen.findByRole("link", { name: "維運設定" })).toHaveAttribute("href", "/ops/settings");
  });
});

