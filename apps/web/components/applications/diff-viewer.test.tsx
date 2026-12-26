import type { BuildDiff } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { DiffViewer } from "./diff-viewer";

const TWO_FILES = [
  "diff --git a/api/main.py b/api/main.py",
  "index 111..222 100644",
  "--- a/api/main.py",
  "+++ b/api/main.py",
  "@@ -1,2 +1,2 @@",
  "-old_line",
  "+new_line",
  " same_line",
  "diff --git a/web/page.tsx b/web/page.tsx",
  "new file mode 100644",
  "--- /dev/null",
  "+++ b/web/page.tsx",
  "@@ -0,0 +1 @@",
  "+export default 1;",
].join("\n");

const makeDiff = (overrides: Partial<BuildDiff> = {}): BuildDiff => ({
  build_id: "b-1",
  source: "pull_request",
  pr_number: 7,
  base: "main",
  head: "feature/report",
  files_changed: 2,
  diff: TWO_FILES,
  truncated: false,
  ...overrides,
});

describe("DiffViewer", () => {
  it("依 diff --git 切成多個檔案區塊，標題是檔名", () => {
    render(<DiffViewer diff={makeDiff()} />);
    const first = screen.getByRole("region", { name: "差異：api/main.py" });
    const second = screen.getByRole("region", { name: "差異：web/page.tsx" });
    expect(within(first).getByRole("heading", { level: 4 })).toHaveTextContent("api/main.py");
    expect(within(second).getByText("+export default 1;")).toBeInTheDocument();
    expect(within(first).queryByText("+export default 1;")).not.toBeInTheDocument();
  });

  it("新增行用 ok 色、刪除行用 bad 色、@@ 用 ink-3", () => {
    render(<DiffViewer diff={makeDiff()} />);
    expect(screen.getByText("+new_line").className).toContain("text-ok");
    expect(screen.getByText("-old_line").className).toContain("text-bad");
    expect(screen.getByText("@@ -1,2 +1,2 @@").className).toContain("text-ink-3");
    // 檔案標頭的 +++ / --- 不當成增刪行
    expect(screen.getByText("+++ b/api/main.py").className).not.toContain("text-ok");
    expect(screen.getByText("--- a/api/main.py").className).not.toContain("text-bad");
  });

  it("沒有 diff --git 標頭時，依 --- a/、+++ b/ 切檔", () => {
    const diff = ["--- a/one.txt", "+++ b/one.txt", "@@ -1 +1 @@", "-a", "+b", "--- a/two.txt", "+++ b/two.txt", "@@ -1 +1 @@", "-c", "+d"].join("\n");
    render(<DiffViewer diff={makeDiff({ diff, files_changed: 2 })} />);
    expect(screen.getByRole("region", { name: "差異：one.txt" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "差異：two.txt" })).toBeInTheDocument();
  });

  it("顯示變更檔數與 PR 來源", () => {
    render(<DiffViewer diff={makeDiff()} />);
    expect(screen.getByText(/PR #7 對 main/)).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
  });

  it("分支來源顯示「分支 commit 對 main 目前內容」", () => {
    render(<DiffViewer diff={makeDiff({ source: "branch", pr_number: null, head: "abc1234" })} />);
    expect(screen.getByText(/分支 commit 對 main 目前內容/)).toBeInTheDocument();
  });

  it("空 diff 顯示「沒有差異」", () => {
    render(<DiffViewer diff={makeDiff({ diff: "", files_changed: 0 })} />);
    expect(screen.getByText("沒有差異")).toBeInTheDocument();
    expect(screen.queryByRole("region")).not.toBeInTheDocument();
  });

  it("truncated 時提示只顯示前面部分", () => {
    render(<DiffViewer diff={makeDiff({ truncated: true })} />);
    expect(screen.getByRole("note")).toHaveTextContent("差異太長，只顯示前面部分");
  });

  it("沒有 truncated 就不提示", () => {
    render(<DiffViewer diff={makeDiff()} />);
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });
});
