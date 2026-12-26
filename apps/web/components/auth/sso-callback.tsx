"use client";

import { useSearchParams } from "next/navigation";
import * as React from "react";

import { LoadingState } from "@/components/ui/state";
import { refreshAccessToken } from "@/lib/api-client";
import { navigateAfterLogin, safeNextPath } from "@/lib/auth/route-guard";

/**
 * SSO 完成後後端把瀏覽器導到這裡（refresh cookie 已設好、但前端還沒有 access token）：
 * 呼叫 /auth/refresh 取得 access token，再導向 next。失敗回登入頁並帶 error。
 */
export function SsoCallback() {
  const params = useSearchParams();
  const next = safeNextPath(params.get("next"));

  React.useEffect(() => {
    let cancelled = false;
    void refreshAccessToken({ onSessionExpired: () => {} }).then((ok) => {
      if (cancelled) return;
      navigateAfterLogin(ok ? next : "/login?error=SSO_FAILED");
    });
    return () => {
      cancelled = true;
    };
  }, [next]);

  return <LoadingState label="正在完成登入…" />;
}
