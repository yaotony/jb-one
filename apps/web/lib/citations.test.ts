import { describe, expect, it } from "vitest";

import { knowledgeDocumentHref, parseCitationLine, splitCitations } from "./citations";

const ID = "780ad815-156a-4393-93ad-beeecc6e2627";
const LINE = `- [K1] 差旅規定（段落 2，文件 ID \`${ID}\`）`;

describe("splitCitations：文件末尾的「## 引用來源」", () => {
  it("切出本文與引用清單", () => {
    const { body, citations } = splitCitations(`# PRD\n\n內容\n\n## 引用來源\n\n${LINE}\n- [K2] 設備借用辦法（段落 1，文件 ID \`d-2\`）\n`);
    expect(body).toBe("# PRD\n\n內容");
    expect(citations).toEqual([
      { label: "K1", title: "差旅規定", ordinal: 2, documentId: ID },
      { label: "K2", title: "設備借用辦法", ordinal: 1, documentId: "d-2" },
    ]);
  });

  it("沒有引用區塊、區塊後還有別的章節、或看不懂的內容時原樣保留", () => {
    for (const text of [
      "# PRD\n\n內容",
      `# PRD\n\n## 引用來源\n\n${LINE}\n\n## 附錄\n其他`,
      "# PRD\n\n## 引用來源\n\n- 只是一般的清單\n",
    ]) {
      expect(splitCitations(text)).toEqual({ body: text, citations: [] });
    }
  });

  it("標題裡有全形括號也能解析；沒有編號的行也接受", () => {
    expect(parseCitationLine(`- 請假規則（2026 版）（段落 3，文件 ID \`${ID}\`）`)).toEqual({
      label: null,
      title: "請假規則（2026 版）",
      ordinal: 3,
      documentId: ID,
    });
    expect(parseCitationLine("隨便一行")).toBeNull();
  });

  it("知識庫文件連結", () => {
    expect(knowledgeDocumentHref(ID)).toBe(`/settings/knowledge?document=${ID}`);
  });
});
