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

  it("/projects/[id]/workspace：首頁 / 專案 / 專案明細 / AI 開發工作區", () => {
    expect(breadcrumbFor("/projects/abc-123/workspace")).toEqual([
      { href: "/", label: "首頁" },
      { href: "/projects", label: "專案" },
      { href: "/projects/abc-123", label: "專案明細" },
      { href: "/projects/abc-123/workspace", label: "AI 開發工作區" },
    ]);
  });

  it("應用程式中心：列表、我的應用、應用明細", () => {
    expect(breadcrumbFor("/applications").map((c) => c.label)).toEqual(["首頁", "應用程式中心"]);
    expect(breadcrumbFor("/applications/mine").map((c) => c.label)).toEqual(["首頁", "應用程式中心", "我的應用"]);
    expect(breadcrumbFor("/applications/a-1").map((c) => c.label)).toEqual(["首頁", "應用程式中心", "應用明細"]);
  });

  it("發布核准：列表與申請明細", () => {
    expect(breadcrumbFor("/applications/releases").map((c) => c.label)).toEqual(["首頁", "發布核准"]);
    expect(breadcrumbFor("/applications/releases/r-1")).toEqual([
      { href: "/", label: "首頁" },
      { href: "/applications/releases", label: "發布核准" },
      { href: "/applications/releases/r-1", label: "申請明細" },
    ]);
  });

  it("QA 自動測試：首頁 / QA 自動測試", () => {
    expect(breadcrumbFor("/qa")).toEqual([
      { href: "/", label: "首頁" },
      { href: "/qa", label: "QA 自動測試" },
    ]);
  });

  it("不認得的路徑只有首頁", () => {
    expect(breadcrumbFor("/projects/a/b").map((c) => c.label)).toEqual(["首頁"]);
    expect(breadcrumbFor("/unknown").map((c) => c.label)).toEqual(["首頁"]);
  });
});
