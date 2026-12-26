/** 路由守衛的純函式：middleware 與登入頁共用，方便單元測試。 */

export const DEFAULT_AFTER_LOGIN = "/dashboard";

/** 不需要登入的路徑：/login 與底下所有頁面（含 /login/callback）。 */
export function isPublicPath(pathname: string): boolean {
  return pathname === "/login" || pathname.startsWith("/login/");
}

/** `next` 只接受站內路徑，避免被拿來做 open redirect；登入頁本身也不當目的地。 */
export function safeNextPath(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.includes("\\")) {
    return DEFAULT_AFTER_LOGIN;
  }
  if (isPublicPath(next.split(/[?#]/)[0] ?? next)) return DEFAULT_AFTER_LOGIN;
  return next;
}

export function loginPath(next?: string): string {
  return next ? `/login?next=${encodeURIComponent(next)}` : "/login";
}

/** 回傳要導向的路徑；不需要導向回傳 null。 */
export function resolveGuardRedirect(pathname: string, search: string, hasSession: boolean): string | null {
  if (hasSession || isPublicPath(pathname)) return null;
  return loginPath(`${pathname}${search}`);
}

/**
 * 登入（或 SSO 完成）後的導向。一定要整頁導向，不能用 `router.replace`：
 * 登入頁的側邊選單 `<Link>` 會預先抓取受保護頁面，未登入時拿到的是 middleware 的
 * 307 → `/login?next=…`，Next 的 client router 會把這個結果留在快取；之後 `router.replace(next)`
 * 直接用快取的導向，使用者就被彈回登入頁（dev 模式不 prefetch，所以本機看不到，`next start` 才會）。
 */
export function navigateAfterLogin(path: string): void {
  window.location.assign(path);
}
