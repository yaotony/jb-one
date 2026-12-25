"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";
import { filterNavByPermissions } from "./filter-nav";
import { isActive, NAV_ITEMS } from "./nav-items";

/**
 * 側欄：筆墨底、232px；目前頁白底。窄於 820px 變成頂部橫列。
 * 底部使用者區：Phase 0 尚未登入，如實顯示「尚未登入」。
 * 傳入 `permissionCodes`（`/auth/me` 的權限碼）時，選單只顯示有權限的項目。
 */
export function Sidebar({ permissionCodes }: { permissionCodes?: readonly string[] }) {
  const pathname = usePathname() ?? "/";
  // 權限碼還沒取得（尚未接上登入）時不過濾；取得後只顯示有權限的項目
  const items = permissionCodes ? filterNavByPermissions(NAV_ITEMS, permissionCodes) : NAV_ITEMS;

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
        {items.map(({ href, label, icon: Icon }) => {
          const active = isActive(pathname, href);
          return (
            <Link
              key={href}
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
          );
        })}
      </nav>

      <div className="border-t border-dashed border-white/25 px-4 py-3 max-tablet:hidden">
        <p className="text-[12.5px] opacity-70">使用者</p>
        <p className="font-medium">尚未登入</p>
      </div>
    </aside>
  );
}
