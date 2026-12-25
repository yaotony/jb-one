"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";

const TABS = [
  { href: "/settings/users", label: "使用者" },
  { href: "/settings/departments", label: "部門" },
  { href: "/settings/roles", label: "角色權限" },
] as const;

/** 三個管理頁之間的切換（不動側欄，所以放在頁面內）。 */
export function AdminTabs() {
  const pathname = usePathname();
  return (
    <nav aria-label="管理分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
      {TABS.map((tab) => {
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
