"use client";

import { Search } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { NAV_ITEMS } from "./nav-items";
import { NotificationBell } from "./notification-bell";

/** 子頁的麵包屑文字：路徑前綴 → 第二層文字。 */
const SUBPAGE_LABELS: { prefix: string; parent: string; label: (rest: string) => string }[] = [
  { prefix: "/projects/", parent: "/projects", label: (rest) => (rest === "new" ? "建立專案" : "專案明細") },
  { prefix: "/applications/", parent: "/applications", label: (rest) => (rest === "mine" ? "我的應用" : "應用明細") },
];

/** 麵包屑：「首頁 / 目前頁」；子頁多一層（例如「首頁 / 專案 / 專案明細」）。 */
export function breadcrumbFor(pathname: string): { href: string; label: string }[] {
  const crumbs = [{ href: "/", label: "首頁" }];
  const current = NAV_ITEMS.find((item) => item.href !== "/" && item.href === pathname);
  if (current) {
    crumbs.push({ href: current.href, label: current.label });
    return crumbs;
  }
  const workspace = /^\/projects\/([^/]+)\/workspace$/.exec(pathname);
  const projects = NAV_ITEMS.find((item) => item.href === "/projects");
  if (workspace && projects) {
    crumbs.push(
      { href: projects.href, label: projects.label },
      { href: `/projects/${workspace[1]}`, label: "專案明細" },
      { href: pathname, label: "AI 開發工作區" },
    );
    return crumbs;
  }
  const releases = NAV_ITEMS.find((item) => item.href === "/applications/releases");
  if (/^\/applications\/releases\/[^/]+$/.test(pathname) && releases) {
    crumbs.push({ href: releases.href, label: releases.label }, { href: pathname, label: "申請明細" });
    return crumbs;
  }
  for (const sub of SUBPAGE_LABELS) {
    const rest = pathname.startsWith(sub.prefix) ? pathname.slice(sub.prefix.length) : "";
    const parent = NAV_ITEMS.find((item) => item.href === sub.parent);
    if (rest && !rest.includes("/") && parent) {
      crumbs.push({ href: parent.href, label: parent.label }, { href: pathname, label: sub.label(rest) });
      break;
    }
  }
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

      <NotificationBell />
    </header>
  );
}
