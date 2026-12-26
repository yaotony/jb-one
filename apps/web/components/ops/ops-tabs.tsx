"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useAuth } from "@/components/auth/auth-provider";
import { filterNavByPermissions } from "@/components/layout/filter-nav";
import { cn } from "@/lib/utils";

/** 維運中心各頁之間的切換（規格書 7.1）；依權限碼過濾，異常詳情 `/ops/incidents/{id}` 屬於「異常紀錄」。 */
const TABS: readonly { href: string; label: string; permission: string }[] = [
  { href: "/ops/monitoring", label: "系統監控", permission: "ops.overview.read" },
  { href: "/ops/incidents", label: "異常紀錄", permission: "ops.incidents.read" },
  { href: "/ops/reports", label: "維運報告", permission: "ops.reports.read" },
  { href: "/ops/rules", label: "告警規則", permission: "ops.rules.manage" },
  { href: "/ops/settings", label: "維運設定", permission: "ops.settings.manage" },
];

export function OpsTabs() {
  const pathname = usePathname();
  const { me } = useAuth();
  const tabs = filterNavByPermissions(TABS, me?.permissions ?? []);
  return (
    <nav aria-label="維運中心分頁" className="mb-4 flex gap-1 overflow-x-auto border-b border-dashed border-rule">
      {tabs.map((tab) => {
        const active = pathname === tab.href || pathname.startsWith(`${tab.href}/`);
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "-mb-px whitespace-nowrap border-b-2 px-3 py-1.5 text-ink-2 hover:text-ink",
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
