"use client";

import type { MeData } from "@jb-one/shared-types";
import { useRouter } from "next/navigation";
import * as React from "react";

import { getMe, logout, refreshAccessToken, setSessionExpiredHandler } from "@/lib/api-client";
import { isPublicPath, loginPath } from "@/lib/auth/route-guard";
import { getAccessToken, hasSessionMarker, subscribeSession } from "@/lib/auth/session";

export type AuthStatus = "loading" | "anonymous" | "authenticated";

export interface AuthContextValue {
  status: AuthStatus;
  me: MeData | null;
  signOut: () => Promise<void>;
}

/** 沒有 Provider 時（例如單獨渲染元件的測試）視為未登入。 */
const AuthContext = React.createContext<AuthContextValue>({
  status: "anonymous",
  me: null,
  signOut: async () => {},
});

export function useAuth(): AuthContextValue {
  return React.useContext(AuthContext);
}

/**
 * 載入目前使用者：
 * - 記憶體有 token → 直接取 `/auth/me`
 * - 沒有 token、但有標記 cookie（重新整理頁面）→ 先 refresh，成功後由 session 事件觸發載入
 * - 兩者都沒有 → 未登入
 */
export function AuthProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [status, setStatus] = React.useState<AuthStatus>("loading");
  const [me, setMe] = React.useState<MeData | null>(null);
  const loadingMe = React.useRef(false);

  const loadMe = React.useCallback(async () => {
    if (loadingMe.current) return;
    loadingMe.current = true;
    try {
      const result = await getMe();
      if (result.ok) {
        setMe(result.data);
        setStatus("authenticated");
      } else {
        setMe(null);
        setStatus("anonymous");
      }
    } finally {
      loadingMe.current = false;
    }
  }, []);

  React.useEffect(() => {
    setSessionExpiredHandler(() => {
      setMe(null);
      setStatus("anonymous");
      const { pathname, search } = window.location;
      if (!isPublicPath(pathname)) router.replace(loginPath(`${pathname}${search}`));
    });
    const unsubscribe = subscribeSession((token) => {
      if (token) void loadMe();
      else {
        setMe(null);
        setStatus("anonymous");
      }
    });

    void (async () => {
      if (getAccessToken()) await loadMe();
      else if (hasSessionMarker()) await refreshAccessToken();
      else setStatus("anonymous");
    })();

    return () => {
      unsubscribe();
      setSessionExpiredHandler(null);
    };
  }, [loadMe, router]);

  const signOut = React.useCallback(async () => {
    await logout();
    setMe(null);
    setStatus("anonymous");
    router.replace("/login");
  }, [router]);

  const value = React.useMemo(() => ({ status, me, signOut }), [status, me, signOut]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
