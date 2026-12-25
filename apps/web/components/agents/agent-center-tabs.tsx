"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";

/**
 * AI Agent 中心各頁之間的切換（規格書 7.1：Agent 管理、任務管理、執行日誌、模型管理）。
 * 目前有 Agent 管理（#30）與模型管理（#25）；任務管理、執行日誌在 #27 加進來。
 */
const TABS: readonly { href: string; label: string }[] = [
  { href: "/agents", label: "Agent 管理" },
  { href: "/agents/models", label: "模型管理" },
];

export function AgentCenterTabs() {
  const pathname = usePathname();
  return (
    <nav aria-label="AI Agent 中心分頁" className="mb-4 flex gap-1 border-b border-dashed border-rule">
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
