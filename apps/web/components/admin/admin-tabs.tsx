"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";

import { useCan } from "./use-can";

const TABS: readonly { href: string; label: string; permission?: string }[] = [
  { href: "/settings/users", label: "使用者" },
  { href: "/settings/departments", label: "部門" },
  { href: "/settings/roles", label: "角色權限" },
  { href: "/settings/audit", label: "操作稽核", permission: "audit_logs.read" },
];

/** 管理頁之間的切換（不動側欄，所以放在頁面內）；操作稽核只有具 `audit_logs.read` 的人看得到。 */
export function AdminTabs() {
  const pathname = usePathname();
  const canAudit = useCan("audit_logs.read");
  const tabs = TABS.filter((tab) => tab.permission === undefined || canAudit);
  return (
    <nav aria-label="管理分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
      {tabs.map((tab) => {
        const active = pathname === tab.href;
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
