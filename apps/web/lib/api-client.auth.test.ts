import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, apiOk, jsonResponse, meFixture } from "@/test/helpers";
import { authFetch, getMe, login, logout, refreshAccessToken } from "./api-client";
import { clearSession, getAccessToken, hasSessionMarker, setAccessToken } from "./auth/session";

const token = (value: string) => apiOk({ access_token: value, token_type: "bearer", expires_in: 900 });
const unauthorized = () => jsonResponse(apiFail("UNAUTHORIZED", "請先登入"), 401);

function setup(handler: (url: string, init: RequestInit) => Response | Promise<Response>) {
  const fetchImpl = vi.fn(async (url: string, init: RequestInit) => handler(url, init));
  const onSessionExpired = vi.fn();
  return {
    fetchImpl,
    onSessionExpired,
    opts: { baseUrl: "http://api.test", fetchImpl: fetchImpl as unknown as typeof fetch, onSessionExpired },
  };
}

beforeEach(() => {
  clearSession();
});

describe("authFetch", () => {
  it("自動帶 Authorization: Bearer", async () => {
    setAccessToken("tok-1");
    const { fetchImpl, opts } = setup(() => jsonResponse(apiOk({ x: 1 })));
    const result = await authFetch("/thing", {}, opts);
    expect(result.ok).toBe(true);
    const init = fetchImpl.mock.calls[0]![1];
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok-1" });
  });

  it("401 → refresh → 用新 token 重試成功", async () => {
    setAccessToken("old");
    const { fetchImpl, opts, onSessionExpired } = setup((url, init) => {
      if (url.endsWith("/api/v1/auth/refresh")) return jsonResponse(token("new"));
      const auth = (init.headers as Record<string, string>).Authorization;
      return auth === "Bearer new" ? jsonResponse(apiOk({ ok: 1 })) : unauthorized();
    });

    const result = await authFetch("/thing", {}, opts);

    expect(result).toMatchObject({ ok: true, data: { ok: 1 } });
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      "http://api.test/thing",
      "http://api.test/api/v1/auth/refresh",
      "http://api.test/thing",
    ]);
    expect(fetchImpl.mock.calls[1]![1]).toMatchObject({ method: "POST", credentials: "include" });
    expect(getAccessToken()).toBe("new");
    expect(onSessionExpired).not.toHaveBeenCalled();
  });

  it("refresh 失敗 → 清除登入狀態並通知導向 /login，回傳原本的 401", async () => {
    setAccessToken("old");
    const { opts, onSessionExpired } = setup((url) =>
      url.endsWith("/auth/refresh") ? unauthorized() : unauthorized(),
    );

    const result = await authFetch("/thing", {}, opts);

    expect(result).toMatchObject({ ok: false, kind: "http", status: 401 });
    expect(getAccessToken()).toBeNull();
    expect(hasSessionMarker()).toBe(false);
    expect(onSessionExpired).toHaveBeenCalledTimes(1);
  });

  it("重試後仍 401 不會無限迴圈（只 refresh 一次）", async () => {
    setAccessToken("old");
    const { fetchImpl, opts } = setup((url) =>
      url.endsWith("/auth/refresh") ? jsonResponse(token("new")) : unauthorized(),
    );
    const result = await authFetch("/thing", {}, opts);
    expect(result).toMatchObject({ ok: false, status: 401 });
    expect(fetchImpl).toHaveBeenCalledTimes(3);
  });

  it("refreshBaseUrl：401 時 refresh 打到指定位址，原請求仍打 baseUrl", async () => {
    setAccessToken("old");
    const { fetchImpl, opts } = setup((url, init) => {
      if (url.endsWith("/api/v1/auth/refresh")) return jsonResponse(token("new"));
      const auth = (init.headers as Record<string, string>).Authorization;
      return auth === "Bearer new" ? jsonResponse(apiOk({ ok: 1 })) : unauthorized();
    });

    const result = await authFetch(
      "/runtime/thing",
      {},
      { ...opts, baseUrl: "http://runtime.test", refreshBaseUrl: "http://api.test" },
    );

    expect(result).toMatchObject({ ok: true, data: { ok: 1 } });
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      "http://runtime.test/runtime/thing",
      "http://api.test/api/v1/auth/refresh",
      "http://runtime.test/runtime/thing",
    ]);
  });

  it("非 401 的錯誤不會觸發 refresh", async () => {
    setAccessToken("t");
    const { fetchImpl, opts } = setup(() => jsonResponse(apiFail("FORBIDDEN", "沒有權限"), 403));
    const result = await authFetch("/thing", {}, opts);
    expect(result).toMatchObject({ ok: false, status: 403 });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("多個請求同時 401 只送一次 refresh", async () => {
    setAccessToken("old");
    const { fetchImpl, opts } = setup(async (url, init) => {
      if (url.endsWith("/auth/refresh")) {
        await new Promise((resolve) => setTimeout(resolve, 10));
        return jsonResponse(token("new"));
      }
      const auth = (init.headers as Record<string, string>).Authorization;
      return auth === "Bearer new" ? jsonResponse(apiOk({})) : unauthorized();
    });

    const results = await Promise.all([authFetch("/a", {}, opts), authFetch("/b", {}, opts), authFetch("/c", {}, opts)]);

    expect(results.every((r) => r.ok)).toBe(true);
    const refreshCalls = fetchImpl.mock.calls.filter(([url]) => url.endsWith("/auth/refresh"));
    expect(refreshCalls).toHaveLength(1);
  });
});

describe("refreshAccessToken", () => {
  it("成功後設定標記 cookie", async () => {
    const { opts } = setup(() => jsonResponse(token("fresh")));
    expect(await refreshAccessToken(opts)).toBe(true);
    expect(getAccessToken()).toBe("fresh");
    expect(hasSessionMarker()).toBe(true);
  });
});

describe("login／getMe／logout", () => {
  it("登入成功：token 進記憶體、設標記、請求帶 credentials 與 JSON body", async () => {
    const { fetchImpl, opts } = setup(() => jsonResponse(token("t-login")));
    const result = await login("E001", "pw", opts);
    expect(result.ok).toBe(true);
    expect(getAccessToken()).toBe("t-login");
    expect(hasSessionMarker()).toBe(true);
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(url).toBe("http://api.test/api/v1/auth/login");
    expect(init).toMatchObject({ method: "POST", credentials: "include" });
    expect(JSON.parse(init.body as string)).toEqual({ identifier: "E001", password: "pw" });
  });

  it("登入失敗不設 token", async () => {
    const { opts } = setup(() => jsonResponse(apiFail("INVALID_CREDENTIALS", "密碼錯誤"), 401));
    const result = await login("E001", "bad", opts);
    expect(result).toMatchObject({ ok: false, status: 401 });
    expect(getAccessToken()).toBeNull();
  });

  it("429 帶出 Retry-After 秒數", async () => {
    const { opts } = setup(
      () =>
        new Response(JSON.stringify(apiFail("RATE_LIMITED", "太頻繁")), {
          status: 429,
          headers: { "Content-Type": "application/json", "Retry-After": "600" },
        }),
    );
    const result = await login("E001", "bad", opts);
    expect(result).toMatchObject({ ok: false, status: 429, retryAfter: 600 });
  });

  it("getMe 回 MeData", async () => {
    setAccessToken("t");
    const { opts } = setup(() => jsonResponse(apiOk(meFixture)));
    const result = await getMe(opts);
    expect(result.ok && result.data.department.name).toBe("資訊中心");
  });

  it("登出：呼叫 /auth/logout 並清除記憶體 token 與標記", async () => {
    setAccessToken("t");
    const { fetchImpl, opts } = setup(() => jsonResponse(apiOk({ message: "已登出" })));
    await logout(opts);
    expect(fetchImpl.mock.calls[0]![0]).toBe("http://api.test/api/v1/auth/logout");
    expect(getAccessToken()).toBeNull();
    expect(hasSessionMarker()).toBe(false);
  });

  it("登出時後端連不上，本機狀態仍清除", async () => {
    setAccessToken("t");
    const { opts } = setup(() => {
      throw new TypeError("offline");
    });
    await logout(opts);
    expect(getAccessToken()).toBeNull();
  });
});
