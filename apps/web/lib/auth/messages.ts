import type { ApiResult } from "../api-client";

/** `/login?error=<code>`（SSO 失敗時由後端導回）對應的訊息：說發生什麼、怎麼辦。 */
const SSO_ERROR_MESSAGES: Record<string, string> = {
  SSO_NOT_LINKED: "這個 Microsoft 帳號還沒對到員工帳號，請聯絡資訊中心。",
  SSO_REJECTED: "Microsoft 登入未通過驗證，請再試一次；持續發生請聯絡資訊中心。",
  SSO_UNAVAILABLE: "Microsoft 登入服務暫時無法使用。",
  RATE_LIMITED: "嘗試次數太多，請稍後再試。",
  SSO_DISABLED: "目前未啟用 Microsoft 登入。",
};

const SSO_FALLBACK = "Microsoft 登入沒有完成，請再試一次；仍失敗請聯絡資訊中心。";

export function ssoErrorMessage(code: string | null | undefined): string | null {
  if (!code) return null;
  return SSO_ERROR_MESSAGES[code] ?? SSO_FALLBACK;
}

/** 帳密登入失敗時要顯示的訊息。 */
export function loginErrorMessage(result: Extract<ApiResult<unknown>, { ok: false }>): string {
  if (result.kind === "network") return "無法連線到伺服器，請確認網路後再試一次。";
  if (result.kind === "invalid-response") return "伺服器回應異常，請稍後再試；持續發生請聯絡資訊中心。";
  if (result.status === 429) {
    const minutes = result.retryAfter ? Math.ceil(result.retryAfter / 60) : null;
    return minutes ? `嘗試次數太多，請 ${minutes} 分鐘後再試` : "嘗試次數太多，請稍後再試";
  }
  if (result.status === 401 || result.status === 422) return result.error.message;
  return "登入暫時無法使用，請稍後再試；持續發生請聯絡資訊中心。";
}
