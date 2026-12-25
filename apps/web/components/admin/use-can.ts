"use client";

import { useAuth } from "@/components/auth/auth-provider";

/** 目前使用者有沒有這個權限碼（來自 `/auth/me`）；未登入或載入中一律 false。 */
export function useCan(code: string): boolean {
  const { me } = useAuth();
  return me?.permissions.includes(code) ?? false;
}
