"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useCan } from "@/components/admin/use-can";
import { cn } from "@/lib/utils";

/**
 * 自動化中心各頁之間的切換（#61／#62）：工作流程（含新增、詳情、編輯）、排程管理、API 整合。
 * API 整合只對有 `integrations.manage` 的人顯示（頁面本身也會再檢查權限）。
 */
const TABS: readonly { href: string; label: string; permission?: string }[] = [
  { href: "/automation/flows", label: "工作流程" },
  { href: "/automation/schedules", label: "排程管理" },
  { href: "/automation/integrations", label: "API 整合", permission: "integrations.manage" },
];

export function AutomationCenterTabs() {
  const pathname = usePathname();
  const canManageIntegrations = useCan("integrations.manage");
  const tabs = TABS.filter((tab) => !tab.permission || canManageIntegrations);
  return (
    <nav aria-label="自動化中心分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
      {tabs.map((tab) => {
        const active = pathname === tab.href || pathname.startsWith(`${tab.href}/`);
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "-mb-px border-b-2 px-3 py-1.5 text-ink-2 hover:text-ink",
              active ? "border-ink font-bold text-ink" : "border-transparent",
            )}
          >
            {tab.label}
          </Link>
        );
      })}
    </nav>
  );
}
