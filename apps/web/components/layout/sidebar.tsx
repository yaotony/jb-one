"use client";

import Link from "next/link";
import * as React from "react";
import { usePathname } from "next/navigation";

import { useAuth } from "@/components/auth/auth-provider";
import { cn } from "@/lib/utils";
import { filterNavByPermissions } from "./filter-nav";
import { activeHref, NAV_ITEMS } from "./nav-items";
import { UserPanel } from "./user-panel";

/**
 * 側欄：筆墨底、232px；目前頁白底。窄於 820px 變成頂部橫列。
 * 底部使用者區見 `UserPanel`（姓名、部門、角色、登出；未登入如實顯示「尚未登入」）。
 * 已登入時，選單依 `/auth/me` 的權限碼過濾（`filterNavByPermissions`）；未登入或尚在載入時維持原狀。
 */
export function Sidebar({ permissionCodes }: { permissionCodes?: readonly string[] }) {
  const pathname = usePathname() ?? "/";
  const { status, me } = useAuth();
  // 明確傳入的權限碼優先；否則用登入者的權限碼。都沒有（未登入、載入中）時不過濾。
  const codes = permissionCodes ?? (status === "authenticated" && me ? me.permissions : undefined);
  const items = codes ? filterNavByPermissions(NAV_ITEMS, codes) : NAV_ITEMS;

  const current = activeHref(pathname, items);

  return (
    <aside
      aria-label="側邊導覽"
      className="flex shrink-0 flex-col bg-[var(--ink)] text-[var(--on-ink)] max-tablet:flex-row max-tablet:items-center max-tablet:overflow-x-auto tablet:sticky tablet:top-0 tablet:h-screen tablet:w-[232px]"
    >
      <div className="px-4 py-4 max-tablet:py-2 tablet:border-b tablet:border-dashed tablet:border-white/25">
        <p className="text-[17px] font-bold leading-tight">JB One</p>
        <p className="data opacity-70 max-tablet:hidden">AI Enterprise Builder</p>
      </div>

      <nav aria-label="主選單" className="flex flex-1 flex-col gap-0.5 p-2 max-tablet:flex-row max-tablet:p-1">
        {items.map(({ href, label, icon: Icon, group }, index) => {
          const active = href === current;
          const groupStart = group !== undefined && group !== items[index - 1]?.group;
          return (
            <React.Fragment key={href}>
              {groupStart ? (
                <p className="mt-2 px-3 pt-1 text-[12px] opacity-60 max-tablet:hidden" data-testid="nav-group">
                  {group}
                </p>
              ) : null}
              <Link
                href={href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex items-center gap-2.5 rounded-[var(--radius)] px-3 py-2 whitespace-nowrap transition-colors",
                  active
                    ? "bg-[var(--paper)] font-bold text-[var(--ink)]"
                    : "text-[var(--on-ink)]/85 hover:bg-white/10",
                )}
              >
                <Icon className="size-4 shrink-0" aria-hidden="true" />
                {label}
              </Link>
            </React.Fragment>
          );
        })}
      </nav>

      <UserPanel />
    </aside>
  );
}
