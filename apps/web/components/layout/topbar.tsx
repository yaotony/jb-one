"use client";

import { Bell, Search } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { Button } from "@/components/ui/button";
import { NAV_ITEMS } from "./nav-items";

/** 麵包屑：「首頁 / 目前頁」；路由都是單層，直接由選單表查標題。 */
export function breadcrumbFor(pathname: string): { href: string; label: string }[] {
  const crumbs = [{ href: "/", label: "首頁" }];
  const current = NAV_ITEMS.find((item) => item.href !== "/" && item.href === pathname);
  if (current) crumbs.push({ href: current.href, label: current.label });
  return crumbs;
}

export function Topbar() {
  const pathname = usePathname() ?? "/";
  const crumbs = breadcrumbFor(pathname);

  return (
    <header className="flex items-center gap-3 border-b border-dashed border-rule bg-paper px-5 py-2.5 max-tablet:px-3">
      <nav aria-label="麵包屑" className="min-w-0 flex-1">
        <ol className="flex items-center gap-1.5 text-ink-3">
          {crumbs.map((crumb, index) => {
            const last = index === crumbs.length - 1;
            return (
              <li key={crumb.href} className="flex items-center gap-1.5">
                {index > 0 ? <span aria-hidden="true">/</span> : null}
                {last ? (
                  <span aria-current="page" className="font-medium text-ink">
                    {crumb.label}
                  </span>
                ) : (
                  <Link href={crumb.href} className="hover:text-ink">
                    {crumb.label}
                  </Link>
                )}
              </li>
            );
          })}
        </ol>
      </nav>

      <div role="search" className="relative w-64 max-tablet:hidden">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-ink-3" aria-hidden="true" />
        <input
          type="search"
          aria-label="搜尋"
          placeholder="搜尋（⌘K）"
          className="field-input pl-8"
          disabled
        />
      </div>

      <Button variant="text" aria-label="通知" disabled>
        <Bell aria-hidden="true" />
      </Button>
    </header>
  );
}
