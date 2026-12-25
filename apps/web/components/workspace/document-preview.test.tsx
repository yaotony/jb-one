import type { Specification, SpecificationItem } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { DocumentPreview } from "./document-preview";

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { id: "u-1", permissions }, signOut: async () => {} }),
}));

const ID = "780ad815-156a-4393-93ad-beeecc6e2627";

const spec = (content: string): Specification => ({
  id: "s-1",
  project_id: "p-1",
  conversation_id: "c-1",
  source_task_id: "t-1a",
  document_type: "prd",
  filename: "PRD.md",
  version: 1,
  status: "draft",
  created_at: "2026-12-25T03:00:00Z",
  content,
  structured: null,
});

const WITH_SOURCES = `# 出差系統 PRD\n\n住宿上限依公司規定 [K1]。\n\n## 引用來源\n\n- [K1] 差旅規定（段落 2，文件 ID \`${ID}\`）\n`;

/** 文件清單的一列（`SpecificationItem`）：Specification 去掉內容欄位。 */
function item(content: string): SpecificationItem {
  const { content: _content, structured: _structured, ...rest } = spec(content);
  void _content;
  void _structured;
  return rest;
}

function open(content: string) {
  mockApi({
    "GET /api/v1/projects/p-1/specifications": () => ok([spec(content)]),
    "GET /api/v1/specifications/s-1": () => ok(spec(content)),
  });
  render(<DocumentPreview document={item(content)} onClose={() => {}} />);
}

describe("文件預覽：引用來源（#64）", () => {
  beforeEach(() => {
    permissions = [];
  });

  it("把「## 引用來源」渲染成清單；沒有 knowledge.manage 只顯示標題、沒有連結", async () => {
    open(WITH_SOURCES);
    const box = await screen.findByTestId("citations");
    const items = within(box).getAllByTestId("citation-item");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent("K1");
    expect(items[0]).toHaveTextContent("差旅規定");
    expect(items[0]).toHaveTextContent("段落 2");
    expect(within(box).queryByRole("link")).toBeNull();
    // 本文仍在，原始的引用清單不會重複出現在 Markdown 裡
    const preview = screen.getByTestId("markdown-preview");
    expect(preview).toHaveTextContent("住宿上限依公司規定 [K1]");
    expect(screen.getAllByRole("heading", { name: "引用來源" })).toHaveLength(1);
  });

  it("有 knowledge.manage 的人可以點開知識庫文件", async () => {
    permissions = ["knowledge.manage"];
    open(WITH_SOURCES);
    const link = await screen.findByRole("link", { name: "差旅規定" });
    expect(link).toHaveAttribute("href", `/settings/knowledge?document=${ID}`);
  });

  it("沒有引用區塊的文件不顯示清單", async () => {
    open("# 出差系統 PRD\n\n內容");
    await screen.findByTestId("markdown-preview");
    expect(screen.queryByTestId("citations")).toBeNull();
  });
});

describe("文件預覽：載入失敗", () => {
  it("顯示錯誤", async () => {
    mockApi({
      "GET /api/v1/projects/p-1/specifications": () => ok([]),
      "GET /api/v1/specifications/s-1": () => fail(404, "NOT_FOUND", "找不到文件"),
    });
    render(<DocumentPreview document={item("x")} onClose={() => {}} />);
    expect(await screen.findByText("無法載入文件")).toBeInTheDocument();
  });
});
