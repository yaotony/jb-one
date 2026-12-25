import { Bot, Home, FolderKanban, LayoutDashboard, LogIn, ScrollText, Settings, type LucideIcon } from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** 看到這個項目需要的權限碼；沒寫代表所有人都看得到。過濾見 `filterNavByPermissions`。 */
  permission?: string;
}

/** 側欄選單：Phase 0 只放這幾項（規格書 7.1 其餘項目之後的 Phase 才出現）。 */
export const NAV_ITEMS: readonly NavItem[] = [
  { href: "/", label: "首頁", icon: Home },
  { href: "/login", label: "登入", icon: LogIn },
  { href: "/dashboard", label: "儀表板", icon: LayoutDashboard },
  { href: "/projects", label: "專案", icon: FolderKanban, permission: "projects.read" },
  // AI Agent 中心（規格書 7.1）：預設進 Agent 管理，分頁有任務管理、模型管理（agent-center-tabs）。
  { href: "/agents", label: "AI Agent 中心", icon: Bot, permission: "agents.read" },
  { href: "/settings", label: "設定", icon: Settings, permission: "settings.manage" },
  // Auditor、Department Admin 沒有 settings.manage，所以操作稽核獨立列一項，依 audit_logs.read 顯示。
  { href: "/settings/audit", label: "操作稽核", icon: ScrollText, permission: "audit_logs.read" },
];

export function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

/** 目前頁對應的選單項目：符合的項目中取最長的 href（`/settings/audit` 不同時點亮 `/settings`）。 */
export function activeHref(pathname: string, items: readonly NavItem[]): string | undefined {
  return items
    .filter((item) => isActive(pathname, item.href))
    .reduce<string | undefined>(
      (best, item) => (best === undefined || item.href.length > best.length ? item.href : best),
      undefined,
    );
}
