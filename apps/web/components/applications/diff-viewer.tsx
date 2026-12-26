import type { BuildDiff } from "@jb-one/shared-types";

import { cn } from "@/lib/utils";

interface DiffFile {
  name: string;
  lines: string[];
}

/** 取出 `a/x`、`b/x` 前綴後的路徑；`/dev/null` 回 null。 */
function stripPrefix(raw: string): string | null {
  const path = raw.trim().split("\t")[0] ?? "";
  if (path === "/dev/null") return null;
  return path.replace(/^[ab]\//, "");
}

function nameFromGitHeader(line: string): string {
  const match = /^diff --git a\/(.+?) b\/(.+)$/.exec(line);
  return match?.[2] ?? line.slice("diff --git ".length);
}

/** 把 unified diff 依 `diff --git`（或單獨的 `--- a/`、`+++ b/`）切成檔案。 */
export function splitDiff(diff: string): DiffFile[] {
  const files: DiffFile[] = [];
  let current: (DiffFile & { inHunk: boolean }) | null = null;
  const lines = diff.replace(/\r\n/g, "\n").replace(/\n$/, "").split("\n");

  const start = (name: string) => {
    current = { name, lines: [], inHunk: false };
    files.push(current);
  };

  lines.forEach((line, index) => {
    if (line.startsWith("diff --git ")) {
      start(nameFromGitHeader(line));
    } else if (line.startsWith("--- ") && (lines[index + 1] ?? "").startsWith("+++ ")) {
      // 沒有 diff --git 標頭的格式：遇到 --- / +++ 成對，且上一個檔案已進入內容，就換檔
      if (!current || current.inHunk) start(stripPrefix(line.slice(4)) ?? "");
      if (current && !current.name) current.name = stripPrefix(line.slice(4)) ?? "";
    } else if (line.startsWith("+++ ") && current && !current.inHunk) {
      const name = stripPrefix(line.slice(4));
      if (name) current.name = name;
    } else if (line.startsWith("@@") && current) {
      current.inHunk = true;
    }
    if (!current) start("（未命名檔案）");
    (current as DiffFile).lines.push(line);
  });
  return files;
}

export function lineClass(line: string, inHunk: boolean): string {
  if (!inHunk) return "text-ink-3";
  if (line.startsWith("@@")) return "text-ink-3";
  if (line.startsWith("+")) return "bg-ok-bg text-ok";
  if (line.startsWith("-")) return "bg-bad-bg text-bad";
  return "text-ink";
}

/** 建置的程式碼差異（純展示）：每個檔案一個區塊，新增行 ok 色、刪除行 bad 色、@@ 用 ink-3。 */
export function DiffViewer({ diff }: { diff: BuildDiff }) {
  const sourceText =
    diff.source === "pull_request"
      ? `PR #${diff.pr_number ?? "?"} 對 ${diff.base}`
      : `分支 commit 對 ${diff.base} 目前內容`;
  const files = diff.diff.trim() === "" ? [] : splitDiff(diff.diff);

  return (
    <div data-testid="diff-viewer" className="space-y-3">
      <p className="text-ink-2">
        <span className="data">{diff.files_changed}</span> 個檔案變更 · {sourceText}
      </p>
      {diff.truncated ? (
        <p role="note" className="rounded-[var(--radius)] bg-warn-bg px-3 py-2 text-ink">
          差異太長，只顯示前面部分。
        </p>
      ) : null}
      {files.length === 0 ? <p className="text-ink-3">沒有差異</p> : null}
      {files.map((file, index) => {
        let inHunk = false;
        return (
          <section
            key={`${file.name}-${index}`}
            aria-label={`差異：${file.name}`}
            className="overflow-hidden rounded-[var(--radius)] border border-rule"
          >
            <h4 className="data border-b border-dashed border-rule bg-copy4 px-3 py-1.5 font-bold">{file.name}</h4>
            <pre className="data m-0 overflow-x-auto py-1 text-xs leading-5">
              {file.lines.map((line, i) => {
                if (line.startsWith("@@")) inHunk = true;
                return (
                  <span key={i} className={cn("block min-w-full whitespace-pre px-3", lineClass(line, inHunk))}>
                    {line === "" ? " " : line}
                  </span>
                );
              })}
            </pre>
          </section>
        );
      })}
    </div>
  );
}
