/**
 * 登入狀態：access token 只放在記憶體（重新整理頁面就消失，要靠 refresh cookie 換回來）。
 *
 * 另外寫一個「已登入」標記 cookie `aeb_session=1`，只給 Next.js middleware 判斷要不要導向 /login：
 * refresh token 的 cookie Path 是 `/api/v1/auth`，瀏覽器不會把它帶到前端路由，middleware 看不到。
 * 這個標記不是憑證，沒有任何權限；偽造它只會讓人看到前端空殼，所有資料仍要有效的 access token。
 */

export const SESSION_MARKER_COOKIE = "aeb_session";
/** 與後端 refresh token 預設壽命（14 天）一致；實際有效與否以 /auth/refresh 為準。 */
const MARKER_MAX_AGE_SECONDS = 14 * 24 * 3600;

type Listener = (token: string | null) => void;

let accessToken: string | null = null;
const listeners = new Set<Listener>();

function writeMarker(on: boolean): void {
  if (typeof document === "undefined") return;
  const secure = typeof location !== "undefined" && location.protocol === "https:" ? "; Secure" : "";
  document.cookie = on
    ? `${SESSION_MARKER_COOKIE}=1; Path=/; Max-Age=${MARKER_MAX_AGE_SECONDS}; SameSite=Lax${secure}`
    : `${SESSION_MARKER_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax${secure}`;
}

export function hasSessionMarker(): boolean {
  if (typeof document === "undefined") return false;
  return document.cookie.split(";").some((part) => part.trim() === `${SESSION_MARKER_COOKIE}=1`);
}

export function getAccessToken(): string | null {
  return accessToken;
}

/** 登入或 refresh 成功：token 進記憶體、設標記 cookie。 */
export function setAccessToken(token: string): void {
  accessToken = token;
  writeMarker(true);
  listeners.forEach((listener) => listener(token));
}

/** 登出或 refresh 失敗：清掉記憶體 token 與標記 cookie。 */
export function clearSession(): void {
  accessToken = null;
  writeMarker(false);
  listeners.forEach((listener) => listener(null));
}

export function subscribeSession(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
