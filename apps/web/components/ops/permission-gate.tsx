"use client";

import * as React from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { ErrorState, LoadingState } from "@/components/ui/state";

/** 維運中心頁面的權限檢查：載入中等待、沒有任一所需權限碼就說明誰可以看。 */
export function PermissionGate({
  anyOf,
  title,
  children,
}: {
  anyOf: readonly string[];
  title: string;
  children: (permissions: readonly string[]) => React.ReactNode;
}) {
  const { status, me } = useAuth();
  if (status === "loading") return <LoadingState />;
  const permissions = me?.permissions ?? [];
  if (!anyOf.some((code) => permissions.includes(code))) {
    return <ErrorState title={title}>只有 System Admin、IT Admin 與 Auditor 可以使用維運中心。</ErrorState>;
  }
  return <>{children(permissions)}</>;
}
