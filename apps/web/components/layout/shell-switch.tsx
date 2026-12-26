"use client";

import { usePathname } from "next/navigation";
import * as React from "react";

import { AppShell } from "./app-shell";

/**
 * 依路徑決定外殼：`/apps/` 開頭是應用執行畫面（#82），有自己的外殼（測試環境條＋應用選單），
 * 不包平台的側欄與頂欄；其他路徑包 `AppShell`。
 */
export function ShellSwitch({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() ?? "/";
  if (pathname === "/apps" || pathname.startsWith("/apps/")) return <>{children}</>;
  return <AppShell>{children}</AppShell>;
}
