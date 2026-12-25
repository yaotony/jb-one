import { describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { clientOptions, ok } from "@/test/project-fixtures";
import { makeAttachment } from "@/test/workspace-fixtures";
import { fetchAttachmentBlob, listMessages, uploadAttachment } from "./conversations-api";

describe("conversations-api", () => {
  it("listMessages 帶分頁參數與 Bearer", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({ success: true, data: [], meta: { total: 0 } }));
    await listMessages("c 1", { page: 3, pageSize: 50 }, clientOptions(fetchImpl as unknown as typeof fetch));
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api.test/api/v1/conversations/c%201/messages?page=3&page_size=50");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer test-token");
  });

  it("uploadAttachment 用 multipart（不自己設 Content-Type）並回報進度", async () => {
    const progress: number[] = [];
    let sent: RequestInit | undefined;
    const options = {
      ...clientOptions(vi.fn() as unknown as typeof fetch),
      uploadFetch: (onProgress: (p: number) => void) =>
        (async (_url: RequestInfo | URL, init?: RequestInit) => {
          sent = init;
          onProgress(100);
          return jsonResponse(ok(makeAttachment()), 201);
        }) as typeof fetch,
    };
    const file = new File(["%PDF-1.4"], "需求.pdf", { type: "application/pdf" });
    const result = await uploadAttachment("p-1", file, { conversationId: "c-1", onProgress: (p) => progress.push(p) }, options);

    expect(result.ok).toBe(true);
    expect(progress).toEqual([100]);
    const form = sent?.body as FormData;
    expect((form.get("file") as File).name).toBe("需求.pdf");
    expect(form.get("conversation_id")).toBe("c-1");
    expect(sent?.headers).not.toHaveProperty("Content-Type");
  });

  it("fetchAttachmentBlob 帶 Bearer 取檔；404 回報狀態", async () => {
    const fetchImpl = vi.fn(async (url: RequestInfo | URL) =>
      String(url).endsWith("/thumbnail") ? new Response("nope", { status: 404 }) : new Response("data"),
    );
    const options = clientOptions(fetchImpl as unknown as typeof fetch);
    const file = await fetchAttachmentBlob("a-1", "file", options);
    expect(file.ok && (await file.blob.text())).toBe("data");
    expect(fetchImpl.mock.calls[0]![0]).toBe("http://api.test/api/v1/attachments/a-1");
    expect(await fetchAttachmentBlob("a-1", "thumbnail", options)).toEqual({ ok: false, status: 404 });
  });
});
