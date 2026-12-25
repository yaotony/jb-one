import { NextResponse, type NextRequest } from "next/server";

import { SESSION_MARKER_COOKIE } from "@/lib/auth/session";
import { resolveGuardRedirect } from "@/lib/auth/route-guard";

/** 沒有「已登入」標記 cookie 的人，開任何非 /login* 頁面都導向 /login?next=<原路徑>。 */
export function middleware(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  const hasSession = request.cookies.get(SESSION_MARKER_COOKIE)?.value === "1";
  const target = resolveGuardRedirect(pathname, search, hasSession);
  if (!target) return NextResponse.next();
  return NextResponse.redirect(new URL(target, request.url));
}

export const config = {
  // 跳過 Next 內部資源與帶副檔名的靜態檔
  matcher: ["/((?!_next/static|_next/image|favicon.ico|.*\\.[a-zA-Z0-9]+$).*)"],
};
