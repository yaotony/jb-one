import { describe, expect, it } from "vitest";

import { breadcrumbFor } from "./topbar";

describe("breadcrumbFor", () => {
  it("一般頁：首頁 / 頁名", () => {
    expect(breadcrumbFor("/dashboard").map((c) => c.label)).toEqual(["首頁", "儀表板"]);
    expect(breadcrumbFor("/").map((c) => c.label)).toEqual(["首頁"]);
  });

  it("/projects/new：首頁 / 專案 / 建立專案", () => {
    expect(breadcrumbFor("/projects/new")).toEqual([
      { href: "/", label: "首頁" },
      { href: "/projects", label: "專案" },
      { href: "/projects/new", label: "建立專案" },
    ]);
  });

  it("/projects/[id]：首頁 / 專案 / 專案明細", () => {
    expect(breadcrumbFor("/projects/abc-123").map((c) => c.label)).toEqual(["首頁", "專案", "專案明細"]);
  });

  it("不認得的路徑只有首頁", () => {
    expect(breadcrumbFor("/projects/a/b").map((c) => c.label)).toEqual(["首頁"]);
    expect(breadcrumbFor("/unknown").map((c) => c.label)).toEqual(["首頁"]);
  });
});
