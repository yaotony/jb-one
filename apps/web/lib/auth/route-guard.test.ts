import { describe, expect, it } from "vitest";

import { isPublicPath, loginPath, resolveGuardRedirect, safeNextPath } from "./route-guard";

describe("resolveGuardRedirect（middleware 的導向邏輯）", () => {
  it("未登入開 /dashboard → /login?next=/dashboard", () => {
    expect(resolveGuardRedirect("/dashboard", "", false)).toBe("/login?next=%2Fdashboard");
  });

  it("原路徑的 query 一併帶回", () => {
    expect(resolveGuardRedirect("/projects", "?page=2", false)).toBe("/login?next=%2Fprojects%3Fpage%3D2");
  });

  it("首頁也要登入", () => {
    expect(resolveGuardRedirect("/", "", false)).toBe("/login?next=%2F");
  });

  it("有登入標記就放行", () => {
    expect(resolveGuardRedirect("/dashboard", "", true)).toBeNull();
  });

  it("/login 與 /login/callback 不需登入", () => {
    expect(resolveGuardRedirect("/login", "?next=/dashboard", false)).toBeNull();
    expect(resolveGuardRedirect("/login/callback", "", false)).toBeNull();
  });

  it("/loginx 不是公開路徑", () => {
    expect(isPublicPath("/loginx")).toBe(false);
  });
});

describe("safeNextPath", () => {
  it("站內路徑原樣保留", () => {
    expect(safeNextPath("/projects?page=2")).toBe("/projects?page=2");
  });

  it.each([null, "", "dashboard", "//evil.com", "https://evil.com", "/\\evil.com", "/login", "/login/callback?x=1"])(
    "%j 退回預設的 /dashboard",
    (value) => {
      expect(safeNextPath(value)).toBe("/dashboard");
    },
  );

  it("loginPath 編碼 next", () => {
    expect(loginPath("/a?b=1")).toBe("/login?next=%2Fa%3Fb%3D1");
    expect(loginPath()).toBe("/login");
  });
});
