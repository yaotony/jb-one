"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";

/**
 * 應用程式中心的分頁：全部應用（`/applications`）、我的應用（`/applications/mine`，有應用角色的應用）、我的待簽（`/applications/inbox`，跨應用等我簽核的項目，#84）、部署（`/applications/deployments`，跨應用的部署管理中心，#78）。
 * 應用明細 `/applications/{id}` 不在分頁裡，側欄仍點亮「應用程式中心」。
 */
const TABS: readonly { href: string; label: string }[] = [
  { href: "/applications", label: "全部應用" },
  { href: "/applications/mine", label: "我的應用" },
  { href: "/applications/inbox", label: "我的待簽" },
  { href: "/applications/deployments", label: "部署" },
];

export function ApplicationCenterTabs() {
  const pathname = usePathname();
  return (
    <nav aria-label="應用程式中心分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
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
