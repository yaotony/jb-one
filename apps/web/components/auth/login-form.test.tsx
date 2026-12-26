import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import LoginPage from "@/app/login/page";
import { clearSession, getAccessToken } from "@/lib/auth/session";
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
  usePathname: () => "/login",
}));

async function submit(identifier = "E001", password = "secret") {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("員工編號或電子郵件"), identifier);
  await user.type(screen.getByLabelText("密碼"), password);
  await user.click(screen.getByRole("button", { name: "登入" }));
}

beforeEach(() => {
  vi.unstubAllEnvs();
  replace.mockClear();
  navigate.mockClear();
  search = "";
  clearSession();
});

describe("登入頁", () => {
  it("正確帳密：token 放記憶體並導向 /dashboard", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse(apiOk({ access_token: "tok", token_type: "bearer", expires_in: 900 })),
    );
    vi.stubGlobal("fetch", fetchMock);
    render(<LoginPage />);

    await submit();

    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/dashboard"));
    expect(getAccessToken()).toBe("tok");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/api\/v1\/auth\/login$/);
    expect(init.credentials).toBe("include");
  });

  it("有 next 時登入後回到原頁", async () => {
    search = "next=%2Fprojects";
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(apiOk({ access_token: "t", token_type: "bearer", expires_in: 900 }))));
    render(<LoginPage />);
    await submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/projects"));
  });

  it("next 指向外部網址時退回 /dashboard", async () => {
    search = "next=https%3A%2F%2Fevil.com";
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(apiOk({ access_token: "t", token_type: "bearer", expires_in: 900 }))));
    render(<LoginPage />);
    await submit();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/dashboard"));
  });

  it("401 顯示後端訊息，不導向、不存 token", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(apiFail("INVALID_CREDENTIALS", "密碼錯誤。再錯 2 次會暫時鎖定 15 分鐘。"), 401),
      ),
    );
    render(<LoginPage />);
    await submit("E001", "bad");
    expect(await screen.findByRole("alert")).toHaveTextContent("密碼錯誤。再錯 2 次會暫時鎖定 15 分鐘。");
    expect(navigate).not.toHaveBeenCalled();
    expect(getAccessToken()).toBeNull();
  });

  it("429 讀 Retry-After 顯示「請 N 分鐘後再試」", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify(apiFail("RATE_LIMITED", "too many")), {
            status: 429,
            headers: { "Content-Type": "application/json", "Retry-After": "840" },
          }),
      ),
    );
    render(<LoginPage />);
    await submit();
    expect(await screen.findByRole("alert")).toHaveTextContent("嘗試次數太多，請 14 分鐘後再試");
  });

  it("連不上後端顯示怎麼辦", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
    render(<LoginPage />);
    await submit();
    expect(await screen.findByRole("alert")).toHaveTextContent("無法連線到伺服器");
  });

  it("SSO 按鈕連到後端 /auth/sso/login 並帶 next", () => {
    vi.stubEnv("NEXT_PUBLIC_SSO_ENABLED", "true");
    search = "next=%2Fprojects";
    render(<LoginPage />);
    const link = screen.getByRole("link", { name: "使用 Microsoft 公司帳號登入" });
    expect(link.getAttribute("href")).toMatch(/\/api\/v1\/auth\/sso\/login\?next=%2Fprojects$/);
  });

  it("NEXT_PUBLIC_SSO_ENABLED 不是 true 時 SSO 按鈕停用並有說明，沒有連結", () => {
    render(<LoginPage />);
    const button = screen.getByRole("button", { name: "使用 Microsoft 公司帳號登入" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription(/目前未啟用 Microsoft 登入/);
    expect(screen.queryByRole("link", { name: "使用 Microsoft 公司帳號登入" })).toBeNull();
  });

  it("/login?error=SSO_NOT_LINKED 顯示對應訊息", () => {
    search = "error=SSO_NOT_LINKED";
    render(<LoginPage />);
    expect(screen.getByRole("alert")).toHaveTextContent("這個 Microsoft 帳號還沒對到員工帳號，請聯絡資訊中心。");
  });

  it.each([
    ["SSO_REJECTED", "Microsoft 登入未通過驗證，請再試一次；持續發生請聯絡資訊中心。"],
    ["SSO_UNAVAILABLE", "Microsoft 登入服務暫時無法使用。"],
    ["RATE_LIMITED", "嘗試次數太多，請稍後再試。"],
    ["SSO_DISABLED", "目前未啟用 Microsoft 登入。"],
  ])("/login?error=%s 顯示後端實際代碼的訊息", (code, text) => {
    search = `error=${code}`;
    render(<LoginPage />);
    expect(screen.getByRole("alert")).toHaveTextContent(text);
  });

  it("後端沒有的舊代碼走通用訊息", () => {
    search = "error=SSO_STATE_INVALID";
    render(<LoginPage />);
    expect(screen.getByRole("alert")).toHaveTextContent("Microsoft 登入沒有完成");
  });

  it("未知的 error 代碼顯示通用訊息", () => {
    search = "error=WHATEVER";
    render(<LoginPage />);
    expect(screen.getByRole("alert")).toHaveTextContent("Microsoft 登入沒有完成");
  });
});
