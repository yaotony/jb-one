import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import LoginCallbackPage from "@/app/login/callback/page";
import { clearSession, getAccessToken, hasSessionMarker } from "@/lib/auth/session";
import { apiFail, apiOk, jsonResponse } from "@/test/helpers";

const replace = vi.fn();
const navigate = vi.fn();
vi.mock("@/lib/auth/route-guard", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth/route-guard")>()),
  navigateAfterLogin: (path: string) => navigate(path),
}));
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
  useSearchParams: () => new URLSearchParams(search),
}));

beforeEach(() => {
  replace.mockClear();
  navigate.mockClear();
  search = "";
  clearSession();
});

describe("/login/callback", () => {
  it("呼叫 /auth/refresh 取得 access token 後導向 next", async () => {
    search = "next=%2Fprojects";
    const fetchMock = vi.fn(async () => jsonResponse(apiOk({ access_token: "sso", token_type: "bearer", expires_in: 900 })));
    vi.stubGlobal("fetch", fetchMock);

    render(<LoginCallbackPage />);
    expect(screen.getByRole("status")).toHaveTextContent("正在完成登入");

    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/projects"));
    expect(getAccessToken()).toBe("sso");
    expect(hasSessionMarker()).toBe(true);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/api\/v1\/auth\/refresh$/);
    expect(init).toMatchObject({ method: "POST", credentials: "include" });
  });

  it("沒有 next 導向 /dashboard", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(apiOk({ access_token: "sso", token_type: "bearer", expires_in: 900 }))));
    render(<LoginCallbackPage />);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/dashboard"));
  });

  it("refresh 失敗回登入頁並帶 error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(apiFail("UNAUTHORIZED", "登入已失效"), 401)));
    render(<LoginCallbackPage />);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/login?error=SSO_FAILED"));
    expect(getAccessToken()).toBeNull();
  });
});
