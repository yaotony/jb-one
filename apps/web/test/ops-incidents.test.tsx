import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import IncidentsRoute from "@/app/ops/incidents/page";
import { IncidentDetail } from "@/components/ops/incident-detail";
import { IncidentsList } from "@/components/ops/incidents-list";

import { mockApi, ok, fail } from "./admin-helpers";
import { fakeEventSources } from "./event-source";
import { ME_ID, incident, incidentDetail, incidentEvent, streamEvent } from "./ops-fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/ops/incidents" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: ME_ID, permissions }, signOut: async () => {} }),
}));

const IT_ADMIN = ["ops.overview.read", "ops.incidents.read", "ops.incidents.manage", "ops.rules.manage"];
const AUDITOR = ["ops.overview.read", "ops.incidents.read"];

const page = (items: ReturnType<typeof incident>[], total = items.length, current = 1) =>
  ok(items, { page: current, page_size: 20, total });

describe("異常紀錄列表 /ops/incidents", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  it("渲染欄位、嚴重度與狀態標籤，列連到詳情", async () => {
    mockApi({
      "GET /api/v1/ops/incidents": () =>
        page([
          incident(),
          incident({ id: "inc-2", severity: "critical", status: "waiting_human", title: "Redis 掛了", service: "redis", rule_code: "service_unhealthy" }),
          incident({ id: "inc-3", severity: "low", status: "false_positive", resolved_at: "2026-12-25T02:00:00Z", application_id: "app-9" }),
        ]),
    });
    render(<IncidentsRoute />);

    expect(screen.getByRole("heading", { level: 1, name: "異常紀錄" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "異常清單" });
    for (const header of ["嚴重度", "異常", "狀態", "服務／應用", "次數", "最近觸發"]) {
      expect(within(table).getByRole("columnheader", { name: header })).toBeInTheDocument();
    }
    const first = within(screen.getByTestId("incident-inc-1"));
    expect(first.getByText("高")).toBeInTheDocument();
    expect(first.getByText("待處理")).toBeInTheDocument();
    expect(first.getByRole("link", { name: "API 5xx 比例過高" })).toHaveAttribute("href", "/ops/incidents/inc-1");
    const second = within(screen.getByTestId("incident-inc-2"));
    expect(second.getByText("嚴重")).toBeInTheDocument();
    expect(second.getByText("待人工處置")).toBeInTheDocument();
    const third = within(screen.getByTestId("incident-inc-3"));
    expect(third.getByText("誤報")).toBeInTheDocument();
    expect(third.getByText("app-9")).toBeInTheDocument();
  });

  it("篩選：嚴重度、狀態、服務、應用、時間都帶進查詢，並回到第 1 頁", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({ "GET /api/v1/ops/incidents": () => page([incident()], 45) });
    render(<IncidentsList />);
    await screen.findByRole("table", { name: "異常清單" });
    expect(calls[0]!.url.searchParams.get("page")).toBe("1");
    expect(calls[0]!.url.searchParams.has("severity")).toBe(false);

    await user.click(screen.getByRole("button", { name: "下一頁" }));
    await waitFor(() => expect(calls.at(-1)!.url.searchParams.get("page")).toBe("2"));

    await user.selectOptions(screen.getByLabelText("嚴重度"), "critical");
    await user.selectOptions(screen.getByLabelText("狀態"), "waiting_human");
    await user.type(screen.getByLabelText("服務"), "api");
    await user.type(screen.getByLabelText("應用 ID"), "app-1");
    await user.type(screen.getByLabelText("時間起"), "2026-12-24T00:00");
    await user.type(screen.getByLabelText("時間迄"), "2026-12-25T00:00");
    await user.click(screen.getByRole("button", { name: "套用篩選" }));

    await waitFor(() => expect(calls.at(-1)!.url.searchParams.get("severity")).toBe("critical"));
    const query = calls.at(-1)!.url.searchParams;
    expect(query.get("status")).toBe("waiting_human");
    expect(query.get("service")).toBe("api");
    expect(query.get("application_id")).toBe("app-1");
    expect(query.get("page")).toBe("1");
    expect(query.get("from")).toMatch(/^2026-12-2\dT.*Z$/);
    expect(query.get("to")).toMatch(/^2026-12-2\dT.*Z$/);

    await user.click(screen.getByRole("button", { name: "清除" }));
    await waitFor(() => expect(calls.at(-1)!.url.searchParams.has("severity")).toBe(false));
  });

  it("分頁：顯示總筆數與頁碼，第一頁不能上一頁", async () => {
    mockApi({ "GET /api/v1/ops/incidents": () => page([incident()], 45) });
    render(<IncidentsList />);
    await screen.findByRole("table", { name: "異常清單" });
    const nav = screen.getByRole("navigation", { name: "分頁" });
    expect(nav).toHaveTextContent("共 45 筆，第 1 / 3 頁");
    expect(within(nav).getByRole("button", { name: "上一頁" })).toBeDisabled();
  });

  it("空狀態：沒有異常與沒有符合條件分開說明", async () => {
    const user = userEvent.setup();
    mockApi({ "GET /api/v1/ops/incidents": () => page([]) });
    render(<IncidentsList />);
    expect(await screen.findByText("目前沒有異常紀錄")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("嚴重度"), "low");
    await user.click(screen.getByRole("button", { name: "套用篩選" }));
    expect(await screen.findByText("沒有符合條件的異常")).toBeInTheDocument();
  });

  it("沒有 ops.incidents.read（一般成員）：顯示沒有權限，不打 API", () => {
    permissions = ["projects.read"];
    const { fn } = mockApi({});
    render(<IncidentsList />);
    expect(screen.getByRole("alert")).toHaveTextContent("沒有權限檢視異常紀錄");
    expect(fn).not.toHaveBeenCalled();
  });

  it("載入失敗：顯示錯誤", async () => {
    mockApi({ "GET /api/v1/ops/incidents": () => fail(500, "INTERNAL_ERROR", "伺服器錯誤") });
    render(<IncidentsList />);
    expect(await screen.findByRole("alert")).toHaveTextContent("伺服器錯誤");
  });

  it("SSE：收到異常事件時重新載入列表", async () => {
    let calls = 0;
    mockApi({
      "GET /api/v1/ops/incidents": () => {
        calls += 1;
        return page(calls === 1 ? [incident()] : [incident(), incident({ id: "inc-new", title: "新的異常" })]);
      },
      "POST /api/v1/ops/events/ticket": () => ok({ ticket: "tk-1", expires_in: 60 }),
    });
    const sources = fakeEventSources();
    render(<IncidentsList eventSource={sources.factory} />);
    await screen.findByRole("table", { name: "異常清單" });
    await waitFor(() => expect(sources.instances).toHaveLength(1));
    expect(sources.latest()!.url).toContain("/api/v1/ops/incidents/events?ticket=tk-1");

    act(() => sources.latest()!.emit(streamEvent({ incident_id: "inc-new" }, "open")));
    expect(await screen.findByText("新的異常")).toBeInTheDocument();
  });
});

describe("異常詳情", () => {
  beforeEach(() => {
    permissions = [...IT_ADMIN];
  });

  function backend(
    detail = incidentDetail({ status: "open" }),
    events = [incidentEvent({ id: 1, payload: { kind: "created", rule_code: "api_5xx_ratio" } })],
  ) {
    const routes = {
      "GET /api/v1/ops/incidents/inc-1": () => ok(detail),
      "GET /api/v1/ops/incidents/inc-1/events": () => ok(events),
      "GET /api/v1/ops/incidents/inc-1/actions": () => ok([]),
      "POST /api/v1/ops/events/ticket": () => ok({ ticket: "tk-1", expires_in: 60 }),
    };
    return routes;
  }

  const buttons = () =>
    within(screen.getByRole("region", { name: "處置動作" }))
      .getAllByRole("button")
      .map((b) => b.textContent);

  it("時間軸依序顯示 alert／diagnosis／action／verification／note／status_change", async () => {
    const events = [
      incidentEvent({ id: 1, type: "alert", payload: { kind: "created", rule_code: "api_5xx_ratio" } }),
      incidentEvent({ id: 2, type: "diagnosis", actor: "agent", event_type: "incident.action", payload: { kind: "diagnosis", summary: "疑似資料庫連線池耗盡" } }),
      incidentEvent({ id: 3, type: "action", actor: "agent", event_type: "incident.action", payload: { kind: "restart", action: "重啟 api container" } }),
      incidentEvent({ id: 4, type: "verification", actor: "agent", event_type: "incident.action", payload: { kind: "verified", result: "健康檢查通過" } }),
      incidentEvent({ id: 5, type: "note", actor: "user", event_type: "incident.action", payload: { kind: "note", note: "已通知 DBA" } }),
      incidentEvent({ id: 6, type: "status_change", event_type: "incident.updated", payload: { kind: "status_change", from: "open", to: "acknowledged" } }),
    ];
    mockApi(backend(incidentDetail({ status: "acknowledged" }), events));
    render(<IncidentDetail incidentId="inc-1" />);

    const timeline = await screen.findByRole("list", { name: "異常時間軸" });
    const items = within(timeline).getAllByRole("listitem");
    expect(items.map((li) => li.getAttribute("data-type"))).toEqual([
      "alert", "diagnosis", "action", "verification", "note", "status_change",
    ]);
    expect(items[1]).toHaveTextContent("疑似資料庫連線池耗盡");
    expect(items[1]).toHaveTextContent("Maintenance Agent");
    expect(items[2]).toHaveTextContent("重啟 api container");
    expect(items[3]).toHaveTextContent("健康檢查通過");
    expect(items[4]).toHaveTextContent("已通知 DBA");
    expect(items[5]).toHaveTextContent("狀態 待處理 → 已確認");
  });

  it("動作按鈕依狀態：open 有確認、轉人工、誤報；沒有解決", async () => {
    mockApi(backend(incidentDetail({ status: "open" })));
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).toEqual(["確認", "標記誤報", "指派給我", "加備註"]);
  });

  it("acknowledged：轉人工、誤報（沒有確認、沒有解決）；waiting_human：解決、誤報；已關閉：沒有轉換按鈕", async () => {
    mockApi(backend(incidentDetail({ status: "acknowledged" })));
    const first = render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).toEqual(["交人工處理", "標記誤報", "指派給我", "加備註"]);
    first.unmount();

    mockApi(backend(incidentDetail({ status: "waiting_human", assigned_to: ME_ID })));
    const second = render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).toEqual(["標記已解決", "標記誤報", "取消指派", "加備註"]);
    second.unmount();

    mockApi(backend(incidentDetail({ status: "false_positive", resolved_at: "2026-12-25T02:00:00Z" })));
    render(<IncidentDetail incidentId="inc-1" />);
    await screen.findByRole("region", { name: "處置動作" });
    expect(buttons()).toEqual(["加備註"]);
    expect(screen.getByText("這筆異常已關閉。")).toBeInTheDocument();
  });

  it("Auditor（只有 read）：看得到時間軸，沒有任何動作按鈕", async () => {
    permissions = [...AUDITOR];
    mockApi(backend(incidentDetail({ status: "open" })));
    render(<IncidentDetail incidentId="inc-1" />);
    expect(await screen.findByRole("list", { name: "異常時間軸" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "處置動作" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "確認" })).not.toBeInTheDocument();
    expect(screen.getByText(/唯讀/)).toBeInTheDocument();
  });

  it("確認：送出 acknowledge 並重新載入詳情與時間軸", async () => {
    const user = userEvent.setup();
    let status: "open" | "acknowledged" = "open";
    const { calls } = mockApi({
      ...backend(),
      "GET /api/v1/ops/incidents/inc-1": () => ok(incidentDetail({ status })),
      "POST /api/v1/ops/incidents/inc-1/acknowledge": () => {
        status = "acknowledged";
        return ok(incidentDetail({ status }));
      },
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "確認" }));
    await waitFor(() => expect(buttons()).toContain("交人工處理"));
    expect(calls.filter((c) => c.key === "POST /api/v1/ops/incidents/inc-1/acknowledge")).toHaveLength(1);
    expect(calls.filter((c) => c.key === "GET /api/v1/ops/incidents/inc-1/events").length).toBeGreaterThanOrEqual(2);
  });

  it("指派給我：assignee_id 帶自己的 id", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      ...backend(),
      "POST /api/v1/ops/incidents/inc-1/assign": () => ok(incidentDetail({ assigned_to: ME_ID })),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "指派給我" }));
    const call = calls.find((c) => c.key === "POST /api/v1/ops/incidents/inc-1/assign")!;
    expect(JSON.parse(call.body!)).toEqual({ assignee_id: ME_ID });
  });

  it("誤報要在頁面內二次確認，取消不送出；確認後才送出", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      ...backend(),
      "POST /api/v1/ops/incidents/inc-1/false-positive": () => ok(incidentDetail({ status: "false_positive" })),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "標記誤報" }));
    const dialog = screen.getByRole("alertdialog", { name: "確定標記為誤報？" });
    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    await user.click(screen.getByRole("button", { name: "標記誤報" }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "標記誤報" }));
    await waitFor(() => expect(calls.some((c) => c.key === "POST /api/v1/ops/incidents/inc-1/false-positive")).toBe(true));
  });

  it("加備註：送出 note 並清空輸入；空白不能送出", async () => {
    const user = userEvent.setup();
    const { calls } = mockApi({
      ...backend(),
      "POST /api/v1/ops/incidents/inc-1/notes": () => ok(incidentEvent({ type: "note" }), {}, 201),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    const submit = await screen.findByRole("button", { name: "加備註" });
    expect(submit).toBeDisabled();
    await user.type(screen.getByLabelText("備註"), "  已通知 DBA  ");
    await user.click(submit);
    await waitFor(() => expect(screen.getByLabelText("備註")).toHaveValue(""));
    const call = calls.find((c) => c.key === "POST /api/v1/ops/incidents/inc-1/notes")!;
    expect(JSON.parse(call.body!)).toEqual({ note: "已通知 DBA" });
  });

  it("動作失敗（409 狀態已被別人改了）：顯示後端訊息", async () => {
    const user = userEvent.setup();
    mockApi({
      ...backend(),
      "POST /api/v1/ops/incidents/inc-1/acknowledge": () => fail(409, "CONFLICT", "異常已不是待處理狀態"),
    });
    render(<IncidentDetail incidentId="inc-1" />);
    await user.click(await screen.findByRole("button", { name: "確認" }));
    expect(await screen.findByText("異常已不是待處理狀態")).toBeInTheDocument();
  });

  it("SSE：收到這筆異常的事件，時間軸即時多一筆並重新載入狀態；別筆異常與重複事件不加", async () => {
    let status: "open" | "acknowledged" = "open";
    mockApi({
      ...backend(),
      "GET /api/v1/ops/incidents/inc-1": () => ok(incidentDetail({ status })),
    });
    const sources = fakeEventSources();
    render(<IncidentDetail incidentId="inc-1" eventSource={sources.factory} />);
    await screen.findByRole("list", { name: "異常時間軸" });
    await waitFor(() => expect(sources.instances).toHaveLength(1));
    expect(sources.latest()!.url).toContain("incident_id=inc-1");
    expect(screen.getAllByRole("listitem")).toHaveLength(1);

    status = "acknowledged";
    const update = streamEvent(
      { id: 50, incident_id: "inc-1", type: "status_change", event_type: "incident.updated", payload: { kind: "status_change", from: "open", to: "acknowledged" } },
      "acknowledged",
    );
    act(() => {
      sources.latest()!.emit(update);
      sources.latest()!.emit(update);
      sources.latest()!.emit(streamEvent({ id: 51, incident_id: "other", payload: { kind: "created" } }));
    });
    expect(await screen.findByText("狀態 待處理 → 已確認")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    await waitFor(() => expect(buttons()).toContain("交人工處理"));
  });

  it("沒有權限：顯示沒有權限，不打 API", () => {
    permissions = [];
    const { fn } = mockApi({});
    render(<IncidentDetail incidentId="inc-1" />);
    expect(screen.getByRole("alert")).toHaveTextContent("沒有權限檢視異常紀錄");
    expect(fn).not.toHaveBeenCalled();
  });
});
