import { Home, FolderKanban, LayoutDashboard, LogIn, Settings, type LucideIcon } from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** 看到這個項目需要的權限碼；沒寫代表所有人都看得到。過濾見 `filterNavByPermissions`。 */
  permission?: string;
}

/** 側欄選單：Phase 0 只放這五項（規格書 7.1 其餘項目之後的 Phase 才出現）。 */
export const NAV_ITEMS: readonly NavItem[] = [
  { href: "/", label: "首頁", icon: Home },
  { href: "/login", label: "登入", icon: LogIn },
  { href: "/dashboard", label: "儀表板", icon: LayoutDashboard },
  { href: "/projects", label: "專案", icon: FolderKanban, permission: "projects.read" },
  { href: "/settings", label: "設定", icon: Settings, permission: "settings.manage" },
];

export function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}
