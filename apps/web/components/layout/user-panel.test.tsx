import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "@/components/auth/auth-provider";
import { clearSession, getAccessToken, hasSessionMarker, setAccessToken } from "@/lib/auth/session";
import { apiFail, apiOk, jsonResponse, meFixture } from "@/test/helpers";
import { UserPanel } from "./user-panel";

const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }) }));

function renderPanel() {
  return render(
    <AuthProvider>
      <UserPanel />
    </AuthProvider>,
  );
}

beforeEach(() => {
  replace.mockClear();
  clearSession();
});

describe("側欄使用者區", () => {
  it("沒有 Provider 時維持「尚未登入」", () => {
    render(<UserPanel />);
    expect(screen.getByText("尚未登入")).toBeInTheDocument();
  });

  it("沒有任何登入跡象時顯示「尚未登入」且不打 API", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();
    expect(await screen.findByText("尚未登入")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("已登入顯示 /auth/me 的姓名、部門、角色", async () => {
    setAccessToken("t");
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(apiOk(meFixture))));
    renderPanel();
    expect(await screen.findByText("王小明")).toBeInTheDocument();
    expect(screen.getByText("資訊中心")).toBeInTheDocument();
    expect(screen.getByText("系統管理員")).toBeInTheDocument();
    // 任何登入者都看得到「通知偏好」入口（#63）
    expect(screen.getByRole("link", { name: "通知偏好" })).toHaveAttribute(
      "href",
      "/settings#notification-preferences-title",
    );
  });

  it("重新整理後（只有標記 cookie）先 refresh 再載入 /auth/me", async () => {
    // 模擬重新整理：記憶體沒有 token，只剩標記 cookie
    document.cookie = "aeb_session=1; Path=/";
    const fetchMock = vi.fn(async (url: string) =>
      url.endsWith("/auth/refresh")
        ? jsonResponse(apiOk({ access_token: "fresh", token_type: "bearer", expires_in: 900 }))
        : jsonResponse(apiOk(meFixture)),
    );
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();
    expect(await screen.findByText("王小明")).toBeInTheDocument();
    expect(getAccessToken()).toBe("fresh");
  });

  it("登出：呼叫 /auth/logout、清除記憶體 token、回 /login", async () => {
    setAccessToken("t");
    const fetchMock = vi.fn(async (url: string) =>
      url.endsWith("/auth/logout") ? jsonResponse(apiOk({ message: "已登出" })) : jsonResponse(apiOk(meFixture)),
    );
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();
    await screen.findByText("王小明");

    await userEvent.setup().click(screen.getByRole("button", { name: "登出" }));

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
    expect(fetchMock.mock.calls.some(([url]) => (url as string).endsWith("/api/v1/auth/logout"))).toBe(true);
    expect(getAccessToken()).toBeNull();
    expect(hasSessionMarker()).toBe(false);
    expect(screen.getByText("尚未登入")).toBeInTheDocument();
  });

  it("token 失效且 refresh 失敗：清狀態並導向 /login?next=", async () => {
    setAccessToken("expired");
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(apiFail("UNAUTHORIZED", "請先登入"), 401)));
    window.history.pushState({}, "", "/projects");
    renderPanel();
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login?next=%2Fprojects"));
    expect(getAccessToken()).toBeNull();
    window.history.pushState({}, "", "/");
  });
});
