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
