import type { ApiResult } from "../api-client";

/** `/login?error=<code>`（SSO 失敗時由後端導回）對應的訊息：說發生什麼、怎麼辦。 */
const SSO_ERROR_MESSAGES: Record<string, string> = {
  SSO_NOT_LINKED: "這個 Microsoft 帳號還沒對到員工帳號，請聯絡資訊中心。",
  SSO_USER_DISABLED: "這個員工帳號已停用，請聯絡資訊中心。",
  SSO_ALREADY_BOUND: "這個員工帳號已綁定另一個 Microsoft 帳號，請聯絡資訊中心解除綁定。",
  SSO_STATE_INVALID: "登入已逾時或被重複使用，請再按一次「使用 Microsoft 公司帳號登入」。",
  SSO_FAILED: "Microsoft 登入沒有完成，請再試一次；仍失敗請聯絡資訊中心。",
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
