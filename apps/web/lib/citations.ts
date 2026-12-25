/**
 * 文件末尾「## 引用來源」區塊的解析（#64）。
 *
 * 區塊由後端依檢索結果產生（apps/agent-engine 的 `requirement/knowledge.py`），一行一個來源：
 * `- [K1] 差旅規定（段落 2，文件 ID `<uuid>`）`。這裡把它從 Markdown 本文切出來，
 * 讓預覽可以把它渲染成清單（有 `knowledge.manage` 的人可以點開知識庫文件）。
 */

export const CITATION_HEADING = "## 引用來源";

export interface ParsedCitation {
  /** 來源編號（K1…），沒有時為 null */
  label: string | null;
  title: string;
  /** 段落序號（從 1 起算） */
  ordinal: number | null;
  documentId: string;
}

const LINE = /^-\s+(?:\[([^\]]+)\]\s+)?(.+?)（段落\s*(\d+)，文件 ID\s*`([^`]+)`）\s*$/;
const SECTION = /(?:^|\n)##[ \t]*引用來源[ \t]*\n([\s\S]*)$/;

export function parseCitationLine(line: string): ParsedCitation | null {
  const match = LINE.exec(line.trim());
  if (!match) return null;
  return {
    label: match[1] ?? null,
    title: (match[2] ?? "").trim(),
    ordinal: Number(match[3]),
    documentId: match[4] ?? "",
  };
}

/**
 * 把 Markdown 切成本文與末尾的引用清單。沒有「## 引用來源」、或區塊後面還有別的 `## ` 章節、
 * 或區塊裡沒有任何看得懂的來源行時，原樣回傳（citations 為空），不吞掉任何內容。
 */
export function splitCitations(markdown: string): { body: string; citations: ParsedCitation[] } {
  const match = SECTION.exec(markdown);
  if (!match) return { body: markdown, citations: [] };
  const rest = match[1] ?? "";
  if (/^##[ \t]/m.test(rest)) return { body: markdown, citations: [] };
  const citations = rest
    .split("\n")
    .map(parseCitationLine)
    .filter((item): item is ParsedCitation => item !== null);
  if (citations.length === 0) return { body: markdown, citations: [] };
  return { body: markdown.slice(0, match.index).trimEnd(), citations };
}

/** 知識庫管理頁開啟指定文件的網址（`KnowledgeAdmin` 讀 `?document=`）。 */
export function knowledgeDocumentHref(documentId: string): string {
  return `/settings/knowledge?document=${encodeURIComponent(documentId)}`;
}
