/**
 * 目前登入者的 access token（只放記憶體，不寫 localStorage）。
 * 登入流程成功後呼叫 `setAccessToken`；登出或 refresh 失敗時傳 null。
 */
let accessToken: string | null = null;

export function getAccessToken(): string | null {
  return accessToken;
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}
