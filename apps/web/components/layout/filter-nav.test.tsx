import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { filterNavByPermissions } from "./filter-nav";
import { activeHref, NAV_ITEMS } from "./nav-items";
import { Sidebar } from "./sidebar";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects" }));

const GENERAL_USER = ["projects.read", "projects.create"];
const AUDITOR = [
  "users.read", "departments.read", "roles.read", "projects.read", "audit_logs.read", "system.health.read",
  "agents.read", "ai.usage.read",
];
const SYSTEM_ADMIN = [
  "users.read", "users.manage", "departments.read", "departments.manage", "roles.read", "roles.manage",
  "projects.read", "projects.create", "projects.manage", "audit_logs.read", "settings.manage", "system.health.read",
  "agents.read", "agents.manage", "ai.usage.read", "integrations.manage", "knowledge.manage", "automation.read", "automation.manage",
  "ops.overview.read", "ops.incidents.read", "ops.incidents.manage", "ops.rules.manage", "ops.settings.manage",
  "ops.reports.read", "ops.reports.manage",
];

const labels = (codes: readonly string[]) => filterNavByPermissions(NAV_ITEMS, codes).map((item) => item.label);

describe("filterNavByPermissions", () => {
  it("General User 看不到系統管理項目（設定）", () => {
    const result = labels(GENERAL_USER);
    expect(result).not.toContain("設定");
    expect(result).toContain("專案");
    expect(result).toContain("儀表板");
  });

  it("Auditor 只有唯讀權限，看不到設定", () => {
    expect(labels(AUDITOR)).not.toContain("設定");
  });

  it("Auditor 看得到 AI Agent 中心（agents.read）；General User 看不到", () => {
    expect(labels(AUDITOR)).toContain("AI Agent 中心");
    expect(labels(GENERAL_USER)).not.toContain("AI Agent 中心");
  });

  it("應用程式中心沒有權限限制：沒有任何權限碼也看得到", () => {
    expect(labels([])).toContain("應用程式中心");
    expect(labels(GENERAL_USER)).toContain("應用程式中心");
  });

  it("有 automation.read 才看得到自動化中心", () => {
    expect(labels([...GENERAL_USER, "automation.read"])).toContain("自動化中心");
    expect(labels(GENERAL_USER)).not.toContain("自動化中心");
    const item = filterNavByPermissions(NAV_ITEMS, ["automation.read"]).find((entry) => entry.label === "自動化中心");
    expect(item?.href).toBe("/automation/flows");
  });

  it("Auditor 看得到操作稽核；General User 看不到", () => {
    expect(labels(AUDITOR)).toContain("操作稽核");
    expect(labels(GENERAL_USER)).not.toContain("操作稽核");
  });

  it("有 knowledge.manage 才看得到知識庫（Department Admin 沒有 settings.manage 也看得到）", () => {
    expect(labels(["knowledge.manage"])).toContain("知識庫");
    expect(labels(["knowledge.manage"])).not.toContain("設定");
    expect(labels(AUDITOR)).not.toContain("知識庫");
    expect(labels(GENERAL_USER)).not.toContain("知識庫");
  });

  it("System Admin 看得到全部", () => {
    expect(labels(SYSTEM_ADMIN)).toEqual(NAV_ITEMS.map((item) => item.label));
  });

  it("沒有任何權限碼：只剩不需要權限的項目", () => {
    const result = filterNavByPermissions(NAV_ITEMS, []);
    expect(result.every((item) => item.permission === undefined)).toBe(true);
    expect(result.map((item) => item.label)).not.toContain("專案");
  });

  it("不改動原陣列，保持原本順序", () => {
    const before = NAV_ITEMS.map((item) => item.href);
    const result = filterNavByPermissions(NAV_ITEMS, SYSTEM_ADMIN);
    expect(NAV_ITEMS.map((item) => item.href)).toEqual(before);
    expect(result).not.toBe(NAV_ITEMS);
  });

  it("泛型：自訂項目只看 permission 欄位", () => {
    const items = [{ id: 1 }, { id: 2, permission: "a.read" }, { id: 3, permission: "b.read" }];
    expect(filterNavByPermissions(items, ["a.read"]).map((item) => item.id)).toEqual([1, 2]);
  });
});

describe("Sidebar 依權限碼過濾", () => {
  const hrefs = () =>
    within(screen.getByRole("navigation", { name: "主選單" }))
      .getAllByRole("link")
      .map((a) => a.getAttribute("href"));

  it("General User：沒有 /settings", () => {
    render(<Sidebar permissionCodes={GENERAL_USER} />);
    expect(hrefs()).not.toContain("/settings");
    expect(hrefs()).toContain("/projects");
  });

  it("System Admin：有 /settings", () => {
    render(<Sidebar permissionCodes={SYSTEM_ADMIN} />);
    expect(hrefs()).toContain("/settings");
  });

  it("尚未提供權限碼（登入未接上）：不過濾", () => {
    render(<Sidebar />);
    expect(hrefs()).toContain("/settings");
  });
});

describe("activeHref", () => {
  it("/settings/audit 只點亮操作稽核，不同時點亮設定", () => {
    expect(activeHref("/settings/audit", NAV_ITEMS)).toBe("/settings/audit");
    expect(activeHref("/settings/users", NAV_ITEMS)).toBe("/settings");
    expect(activeHref("/", NAV_ITEMS)).toBe("/");
    // 自動化中心的分頁都點亮同一個項目
    expect(activeHref("/automation/schedules", NAV_ITEMS)).toBe("/automation/flows");
    expect(activeHref("/automation/integrations", NAV_ITEMS)).toBe("/automation/flows");
  });

  it("發布核准只點亮自己，不同時點亮應用程式中心；應用明細仍點亮應用程式中心", () => {
    expect(activeHref("/applications/releases", NAV_ITEMS)).toBe("/applications/releases");
    expect(activeHref("/applications/releases/r-1", NAV_ITEMS)).toBe("/applications/releases");
    expect(activeHref("/applications/a-1", NAV_ITEMS)).toBe("/applications");
    expect(activeHref("/applications/mine", NAV_ITEMS)).toBe("/applications");
  });
});

describe("QA 自動測試選單（P5-b1）", () => {
  it("點亮自己；不需要權限碼，空權限清單也看得到", () => {
    expect(activeHref("/qa", NAV_ITEMS)).toBe("/qa");
    expect(filterNavByPermissions(NAV_ITEMS, []).map((item) => item.href)).toContain("/qa");
  });
});

describe("維運中心選單（P7-d）", () => {
  const OPS_ADMIN = ["ops.overview.read", "ops.incidents.read", "ops.incidents.manage", "ops.rules.manage"];
  const OPS_AUDITOR = ["ops.overview.read", "ops.incidents.read"];
  const OPS_LABELS = ["系統監控", "異常紀錄", "告警規則"];

  it("一般成員看不到維運中心三項", () => {
    for (const label of OPS_LABELS) expect(labels(GENERAL_USER)).not.toContain(label);
  });

  it("管理者看到三項；Auditor 只有系統監控與異常紀錄（沒有 ops.rules.manage）", () => {
    for (const label of OPS_LABELS) expect(labels(OPS_ADMIN)).toContain(label);
    expect(labels(OPS_AUDITOR)).toEqual(expect.arrayContaining(["系統監控", "異常紀錄"]));
    expect(labels(OPS_AUDITOR)).not.toContain("告警規則");
  });

  it("維運報告依 ops.reports.read 顯示（Auditor 有、一般成員沒有）", () => {
    expect(labels([...OPS_AUDITOR, "ops.reports.read"])).toContain("維運報告");
    expect(labels(OPS_AUDITOR)).not.toContain("維運報告");
    expect(labels(GENERAL_USER)).not.toContain("維運報告");
  });

  it("維運設定只有 ops.settings.manage 看得到", () => {
    expect(labels([...OPS_ADMIN, "ops.settings.manage"])).toContain("維運設定");
    expect(labels(OPS_ADMIN)).not.toContain("維運設定");
    expect(labels(OPS_AUDITOR)).not.toContain("維運設定");
  });

  it("側欄：有權限時顯示「維運中心」群組標題與三個連結；沒權限時群組標題也不出現", () => {
    const { unmount } = render(<Sidebar permissionCodes={OPS_ADMIN} />);
    const nav = screen.getByRole("navigation", { name: "主選單" });
    expect(within(nav).getByTestId("nav-group")).toHaveTextContent("維運中心");
    expect(within(nav).getByRole("link", { name: "異常紀錄" })).toHaveAttribute("href", "/ops/incidents");
    expect(within(nav).getByRole("link", { name: "系統監控" })).toHaveAttribute("href", "/ops/monitoring");
    expect(within(nav).getByRole("link", { name: "告警規則" })).toHaveAttribute("href", "/ops/rules");
    unmount();

    render(<Sidebar permissionCodes={GENERAL_USER} />);
    expect(screen.queryByTestId("nav-group")).not.toBeInTheDocument();
  });
});
