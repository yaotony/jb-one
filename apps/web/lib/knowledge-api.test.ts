import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions } from "@/test/project-fixtures";
import {
  deleteKnowledgeDocument,
  listKnowledgeDocuments,
  reprocessKnowledgeDocument,
  updateKnowledgeDocument,
  uploadKnowledgeDocument,
  uploadKnowledgeVersion,
} from "./knowledge-api";

function setup(data: unknown = [], meta: Record<string, unknown> = {}) {
  const fetchImpl = vi.fn(async () => jsonResponse({ success: true, data, meta }));
  const options = clientOptions(fetchImpl as unknown as typeof fetch);
  const last = () => fetchImpl.mock.calls.at(-1) as unknown as [string, RequestInit];
  return { options, last };
}

describe("knowledge-api", () => {
  it("listKnowledgeDocuments 帶分頁與篩選參數，並解析 meta", async () => {
    const { options, last } = setup([], { page: 2, page_size: 10, total: 31 });
    const result = await listKnowledgeDocuments(
      { page: 2, pageSize: 10, status: "active", classification: "internal", processingStatus: "failed", q: " 規章 " },
      options,
    );
    const [url, init] = last();
    expect(url).toBe(
      "http://api.test/api/v1/knowledge/documents?page=2&page_size=10&status=active&classification=internal&processing_status=failed&q=%E8%A6%8F%E7%AB%A0",
    );
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer test-token");
    expect(result.ok && result.data.meta).toEqual({ page: 2, page_size: 10, total: 31 });
  });

  it("uploadKnowledgeDocument 送 multipart 欄位（全公司為空字串），不自己設 Content-Type", async () => {
    const { options, last } = setup({});
    const file = new File(["hello"], "規章.pdf", { type: "application/pdf" });
    await uploadKnowledgeDocument(
      { file, title: "規章", departmentId: "", classification: "confidential" },
      options,
    );
    const [url, init] = last();
    expect(url).toBe("http://api.test/api/v1/knowledge/documents");
    expect(init.method).toBe("POST");
    const form = init.body as FormData;
    expect((form.get("file") as File).name).toBe("規章.pdf");
    expect(form.get("title")).toBe("規章");
    expect(form.get("department_id")).toBe("");
    expect(form.get("classification")).toBe("confidential");
    expect(init.headers).not.toHaveProperty("Content-Type");
  });

  it("updateKnowledgeDocument 可送 department_id: null（全公司）", async () => {
    const { options, last } = setup({});
    await updateKnowledgeDocument("k 1", { department_id: null, status: "disabled" }, options);
    const [url, init] = last();
    expect(url).toBe("http://api.test/api/v1/knowledge/documents/k%201");
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body as string)).toEqual({ department_id: null, status: "disabled" });
  });

  it("刪除、新版本、重試處理的路徑與方法", async () => {
    const { options, last } = setup({});
    await deleteKnowledgeDocument("k1", options);
    expect(last()[0]).toBe("http://api.test/api/v1/knowledge/documents/k1");
    expect(last()[1].method).toBe("DELETE");

    await uploadKnowledgeVersion("k1", new File(["x"], "v2.md"), options);
    expect(last()[0]).toBe("http://api.test/api/v1/knowledge/documents/k1/versions");
    expect(((last()[1].body as FormData).get("file") as File).name).toBe("v2.md");

    await reprocessKnowledgeDocument("k1", options);
    expect(last()[0]).toBe("http://api.test/api/v1/knowledge/documents/k1/reprocess");
    expect(last()[1].method).toBe("POST");
  });
});
