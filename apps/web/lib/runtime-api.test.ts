import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, apiOk, jsonResponse } from "@/test/helpers";

import { API_URL, RUNTIME_URL } from "./config";
import { clearSession, getAccessToken, setAccessToken } from "./auth/session";
import { getManifest } from "./runtime-api";

beforeEach(() => {
  clearSession();
});

describe("runtime-api", () => {
  it("RUNTIME_URL 預設 127.0.0.1:8001", () => {
    expect(RUNTIME_URL).toBe("http://127.0.0.1:8001");
  });

  it("getManifest 打 runtime base URL 的 manifest 路徑（env=test），帶 Authorization", async () => {
    setAccessToken("tok");
    const fetchImpl = vi.fn(async () => jsonResponse(apiOk({ app: {} })));
    const result = await getManifest("it_request", { fetchImpl: fetchImpl as unknown as typeof fetch });
    expect(result.ok).toBe(true);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`${RUNTIME_URL}/runtime/apps/it_request/manifest?env=test`);
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok" });
  });

  it("應用代碼會 URL 編碼", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(apiOk({})));
    await getManifest("a/b", { fetchImpl: fetchImpl as unknown as typeof fetch });
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toContain("/runtime/apps/a%2Fb/manifest");
  });

  it("runtime 回 401：refresh 打到平台 API（不是 runtime）再用新 token 重試", async () => {
    setAccessToken("old");
    const fetchImpl = vi.fn(async (url: string, init: RequestInit) => {
      if (url === `${API_URL}/api/v1/auth/refresh`) {
        return jsonResponse(apiOk({ access_token: "new", token_type: "bearer", expires_in: 900 }));
      }
      const auth = (init.headers as Record<string, string>).Authorization;
      return auth === "Bearer new"
        ? jsonResponse(apiOk({ app: {} }))
        : jsonResponse(apiFail("UNAUTHORIZED", "登入已失效，請重新登入"), 401);
    });

    const result = await getManifest("it_request", {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      onSessionExpired: vi.fn(),
    });

    expect(result.ok).toBe(true);
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      `${RUNTIME_URL}/runtime/apps/it_request/manifest?env=test`,
      `${API_URL}/api/v1/auth/refresh`,
      `${RUNTIME_URL}/runtime/apps/it_request/manifest?env=test`,
    ]);
    expect(getAccessToken()).toBe("new");
  });
});
