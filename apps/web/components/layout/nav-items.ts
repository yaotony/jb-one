import {
  AlertTriangle,
  AppWindow,
  BookOpen,
  Bot,
  ClipboardCheck,
  FileText,
  FlaskConical,
  FolderKanban,
  Home,
  LayoutDashboard,
  LogIn,
  ScrollText,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Activity,
  Wrench,
  Workflow,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** 看到這個項目需要的權限碼；沒寫代表所有人都看得到。過濾見 `filterNavByPermissions`。 */
  permission?: string;
  /** 群組名稱；同一群組的相鄰項目在側欄前面顯示一個小標題（手機橫列不顯示）。 */
  group?: string;
  /** 點亮用的路徑前綴；沒寫就用 `href`。自動化中心的三個分頁都在 `/automation/` 下，所以用它。 */
  matchPrefix?: string;
}

/** 側欄選單：Phase 0 只放這幾項（規格書 7.1 其餘項目之後的 Phase 才出現）。 */
export const NAV_ITEMS: readonly NavItem[] = [
  { href: "/", label: "首頁", icon: Home },
  { href: "/login", label: "登入", icon: LogIn },
  { href: "/dashboard", label: "儀表板", icon: LayoutDashboard },
  { href: "/projects", label: "專案", icon: FolderKanban, permission: "projects.read" },
  // 應用程式中心（#81）：不設權限，所有登入者都看得到（列表只會出現他看得到的應用）。
  { href: "/applications", label: "應用程式中心", icon: AppWindow },
  // 發布核准（P5-e2 #77）：不設權限，所有登入者都看得到（待我核准分頁只會列出輪到他的申請）。
  // `activeHref` 取最長前綴，所以在 `/applications/releases` 底下只亮這一項，不同時亮應用程式中心。
  { href: "/applications/releases", label: "發布核准", icon: ClipboardCheck },
  // QA 自動測試（P5-b1 #75）：條件比照應用程式中心（所有登入者；列表只會出現他看得到的應用）。
  { href: "/qa", label: "QA 自動測試", icon: FlaskConical },
  // AI Agent 中心（規格書 7.1）：預設進 Agent 管理，分頁有任務管理、模型管理（agent-center-tabs）。
  { href: "/agents", label: "AI Agent 中心", icon: Bot, permission: "agents.read" },
  // 維運中心（規格書 7.1，P7-d）：三個項目各依自己的權限碼顯示；一般成員三項都看不到，群組標題隨之消失。
  { href: "/ops/monitoring", label: "系統監控", icon: Activity, permission: "ops.overview.read", group: "維運中心" },
  { href: "/ops/incidents", label: "異常紀錄", icon: AlertTriangle, permission: "ops.incidents.read", group: "維運中心" },
  { href: "/ops/reports", label: "維運報告", icon: FileText, permission: "ops.reports.read", group: "維運中心" },
  { href: "/ops/rules", label: "告警規則", icon: SlidersHorizontal, permission: "ops.rules.manage", group: "維運中心" },
  { href: "/ops/settings", label: "維運設定", icon: Wrench, permission: "ops.settings.manage", group: "維運中心" },
  // 自動化中心（#61／#62）：工作流程、排程管理、API 整合三個分頁（automation-center-tabs）；API 整合分頁只對 integrations.manage 顯示。
  { href: "/automation/flows", label: "自動化中心", icon: Workflow, permission: "automation.read", matchPrefix: "/automation" },
  { href: "/settings", label: "設定", icon: Settings, permission: "settings.manage" },
  // Auditor、Department Admin 沒有 settings.manage，所以操作稽核獨立列一項，依 audit_logs.read 顯示。
  { href: "/settings/audit", label: "操作稽核", icon: ScrollText, permission: "audit_logs.read" },
  // Department Admin 也能管本部門知識文件但沒有 settings.manage，所以知識庫獨立一項，依 knowledge.manage 顯示。
  { href: "/settings/knowledge", label: "知識庫", icon: BookOpen, permission: "knowledge.manage" },
  // 資安掃描（#74）：門檻與最近掃描所有登入者都能看，所以不設權限；例外清單在頁內依 security.manage 顯示。
  { href: "/settings/security", label: "資安掃描", icon: ShieldCheck },
];

export function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

/** 目前頁對應的選單項目：符合的項目中取最長的前綴（`/settings/audit` 不同時點亮 `/settings`）。 */
export function activeHref(pathname: string, items: readonly NavItem[]): string | undefined {
  return items
    .filter((item) => isActive(pathname, item.matchPrefix ?? item.href))
    .reduce<string | undefined>(
      (best, item) => (best === undefined || item.href.length > best.length ? item.href : best),
      undefined,
    );
}
