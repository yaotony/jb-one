import type {
  KnowledgeDocument,
  KnowledgeOptions,
  KnowledgeStats,
} from "@jb-one/shared-types";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import KnowledgePage from "@/app/settings/knowledge/page";
import { AdminTabs } from "@/components/admin/admin-tabs";
import { KnowledgeAdmin } from "@/components/admin/knowledge-admin";
import { filterNavByPermissions } from "@/components/layout/filter-nav";
import { NAV_ITEMS } from "@/components/layout/nav-items";
import { jsonResponse } from "./helpers";

let pathname = "/settings/knowledge";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const doc = (over: Partial<KnowledgeDocument> = {}): KnowledgeDocument => ({
  id: "k-1",
  title: "請假規章",
  filename: "leave.pdf",
  department_id: null,
  department_name: null,
  classification: "internal",
  status: "active",
  version: 1,
  indexed_version: 1,
  mime_type: "application/pdf",
  size_bytes: 2048,
  processing_status: "ready",
  processing_error: null,
  chunk_count: 8,
  hit_count: 12,
  last_hit_at: "2026-12-20T03:04:05Z",
  cloud_allowed: true,
  ai_usable: true,
  searchable: true,
  created_by: "u-1",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  ...over,
});

const stats: KnowledgeStats = {
  total_documents: 5,
  by_status: { active: 4, disabled: 1 },
  by_processing_status: { pending: 0, processing: 1, ready: 3, failed: 1 },
  never_hit_documents: 2,
  ai_unusable_documents: 1,
  top_documents: [{ id: "k-1", title: "請假規章", hit_count: 12, last_hit_at: null }],
};

const options = (over: Partial<KnowledgeOptions> = {}): KnowledgeOptions => ({
  departments: [
    { id: "d-root", name: "總公司", depth: 0 },
    { id: "d-it", name: "資訊部", depth: 1 },
  ],
  allow_company_wide: true,
  classifications: ["public", "internal", "confidential"],
  cloud_blocked_classifications: ["confidential"],
  max_upload_bytes: 1024,
  accepted_extensions: [".pdf", ".txt", ".md"],
  ...over,
});

interface Call {
  key: string;
  body: BodyInit | null | undefined;
}

function mockKnowledge(docs: () => KnowledgeDocument[], opts = options(), extra: Record<string, () => Response> = {}) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input));
      const key = `${(init?.method ?? "GET").toUpperCase()} ${url.pathname}`;
      calls.push({ key, body: init?.body });
      if (extra[key]) return extra[key]();
      const wrap = (data: unknown, meta = {}) => jsonResponse({ success: true, data, meta });
      if (key === "GET /api/v1/knowledge/documents") {
        const list = docs();
        return wrap(list, { page: 1, page_size: 20, total: list.length });
      }
      if (key === "GET /api/v1/knowledge/stats") return wrap(stats);
      if (key === "GET /api/v1/knowledge/options") return wrap(opts);
      throw new Error(`未預期的請求：${key}`);
    }),
  );
  return calls;
}

beforeEach(() => {
  pathname = "/settings/knowledge";
  permissions = ["knowledge.manage"];
});

afterEach(() => {
  vi.useRealTimers();
});

describe("知識庫頁 /settings/knowledge", () => {
  it("渲染標題、統計數字、最常被引用與文件列表", async () => {
    mockKnowledge(() => [doc(), doc({ id: "k-2", title: "資安規範", filename: "sec.md", department_id: "d-it", department_name: "資訊部", classification: "confidential", version: 3 })]);
    render(<KnowledgePage />);

    expect(screen.getByRole("heading", { level: 1, name: "知識庫" })).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "管理分頁" });
    expect(within(tabs).getByRole("link", { name: "知識庫" })).toHaveAttribute("aria-current", "page");

    expect(await screen.findByTestId("kb-total")).toHaveTextContent("5");
    expect(screen.getByTestId("kb-ready")).toHaveTextContent("3");
    expect(screen.getByTestId("kb-failed")).toHaveTextContent("1");
    expect(screen.getByTestId("kb-never-hit")).toHaveTextContent("2");
    expect(screen.getByTestId("kb-ai-unusable")).toHaveTextContent("1");
    expect(within(screen.getByRole("list", { name: "最常被引用" })).getByText("請假規章")).toBeInTheDocument();

    const table = await screen.findByRole("table", { name: "知識庫文件" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    const [, first, second] = rows as [HTMLElement, HTMLElement, HTMLElement];
    expect(within(first).getByText("leave.pdf")).toBeInTheDocument();
    expect(within(first).getByText("全公司")).toBeInTheDocument();
    expect(within(first).getByText("內部")).toBeInTheDocument();
    expect(within(first).getByText("可用")).toBeInTheDocument();
    expect(within(second).getByText("資訊部")).toBeInTheDocument();
    expect(within(second).getByText("機密")).toBeInTheDocument();
  });

  it("狀態標示：failed 顯示錯誤原因、ai_usable=false 顯示標示、processing 顯示處理中", async () => {
    mockKnowledge(() => [
      doc({ id: "a", title: "壞檔", processing_status: "failed", processing_error: "無法解析 PDF 內容" }),
      doc({ id: "b", title: "機密檔", ai_usable: false, classification: "confidential" }),
      doc({ id: "c", title: "處理中檔", processing_status: "processing" }),
    ]);
    render(<KnowledgeAdmin />);
    const table = await screen.findByRole("table", { name: "知識庫文件" });
    const rows = within(table).getAllByRole("row");
    expect(within(rows[1]!).getByText("失敗")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("無法解析 PDF 內容")).toBeInTheDocument();
    expect(within(rows[1]!).queryByText("不可被 AI 使用")).not.toBeInTheDocument();
    expect(within(rows[2]!).getByText("不可被 AI 使用")).toBeInTheDocument();
    expect(within(rows[3]!).getByText("處理中")).toBeInTheDocument();
  });

  it("上傳：標題預設帶檔名、送出 multipart（全公司為空字串）、cloud blocked 分級有提示", async () => {
    const calls = mockKnowledge(() => [doc()], options({ max_upload_bytes: 5000 }), {
      "POST /api/v1/knowledge/documents": () => jsonResponse({ success: true, data: doc({ id: "k-9", title: "新規章" }), meta: {} }, 201),
    });
    const user = userEvent.setup();
    render(<KnowledgeAdmin />);
    await user.click(await screen.findByRole("button", { name: "上傳文件" }));
    const form = await screen.findByRole("form", { name: "上傳文件" });

    const file = new File(["hello"], "新規章.md", { type: "text/markdown" });
    await user.upload(within(form).getByLabelText("檔案"), file);
    expect(within(form).getByLabelText("標題")).toHaveValue("新規章");

    const dept = within(form).getByLabelText("部門") as HTMLSelectElement;
    expect(within(dept).getAllByRole("option").map((o) => o.textContent)).toEqual(["全公司", "總公司", "　資訊部"]);
    expect(dept.value).toBe("");

    expect(within(form).queryByRole("note")).not.toBeInTheDocument();
    await user.selectOptions(within(form).getByLabelText("分級"), "confidential");
    expect(within(form).getByRole("note")).toHaveTextContent("這個分級設定為不送雲端，上傳後不會產生向量、不可被 AI 使用");

    await user.click(within(form).getByRole("button", { name: "上傳" }));
    await waitFor(() => expect(calls.some((c) => c.key === "POST /api/v1/knowledge/documents")).toBe(true));
    const sent = calls.find((c) => c.key === "POST /api/v1/knowledge/documents")!.body as FormData;
    expect((sent.get("file") as File).name).toBe("新規章.md");
    expect(sent.get("title")).toBe("新規章");
    expect(sent.get("department_id")).toBe("");
    expect(sent.get("classification")).toBe("confidential");
    expect(await screen.findByRole("status")).toHaveTextContent("已上傳「新規章」");
  });

  it("上傳：副檔名不支援或超過大小時前端先擋，不送出", async () => {
    const calls = mockKnowledge(() => [doc()], options({ max_upload_bytes: 10 }));
    const user = userEvent.setup({ applyAccept: false });
    render(<KnowledgeAdmin />);
    await user.click(await screen.findByRole("button", { name: "上傳文件" }));
    const form = await screen.findByRole("form", { name: "上傳文件" });
    const input = within(form).getByLabelText("檔案");

    await user.upload(input, new File(["x"], "a.exe"));
    expect(within(form).getByRole("alert")).toHaveTextContent("不支援這種檔案格式");

    await user.upload(input, new File(["x".repeat(50)], "big.pdf"));
    expect(within(form).getByRole("alert")).toHaveTextContent("超過上限");

    await user.click(within(form).getByRole("button", { name: "上傳" }));
    expect(calls.some((c) => c.key.startsWith("POST"))).toBe(false);
  });

  it("Department Admin（不可選全公司）：部門下拉沒有「全公司」", async () => {
    mockKnowledge(() => [doc()], options({ allow_company_wide: false, max_upload_bytes: 5000 }));
    const user = userEvent.setup();
    render(<KnowledgeAdmin />);
    await user.click(await screen.findByRole("button", { name: "上傳文件" }));
    const dept = within(await screen.findByRole("form", { name: "上傳文件" })).getByLabelText("部門");
    expect(within(dept).queryByRole("option", { name: "全公司" })).not.toBeInTheDocument();
  });

  it("上傳失敗時直接顯示後端 error.message", async () => {
    mockKnowledge(() => [doc()], options({ max_upload_bytes: 5000 }), {
      "POST /api/v1/knowledge/documents": () =>
        jsonResponse({ success: false, error: { code: "CONFLICT", message: "已有同名文件", details: [] } }, 409),
    });
    const user = userEvent.setup();
    render(<KnowledgeAdmin />);
    await user.click(await screen.findByRole("button", { name: "上傳文件" }));
    const form = await screen.findByRole("form", { name: "上傳文件" });
    await user.upload(within(form).getByLabelText("檔案"), new File(["x"], "a.md"));
    await user.click(within(form).getByRole("button", { name: "上傳" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("已有同名文件");
  });

  it("編輯：改成全公司時 PATCH 送 department_id: null", async () => {
    const calls = mockKnowledge(
      () => [doc({ department_id: "d-it", department_name: "資訊部" })],
      options(),
      { "PATCH /api/v1/knowledge/documents/k-1": () => jsonResponse({ success: true, data: doc(), meta: {} }) },
    );
    const user = userEvent.setup();
    render(<KnowledgeAdmin />);
    await user.click(await screen.findByRole("button", { name: "編輯 請假規章" }));
    const form = await screen.findByRole("form", { name: "編輯文件" });
    await user.selectOptions(within(form).getByLabelText("部門"), "全公司");
    await user.click(within(form).getByRole("button", { name: "儲存" }));
    await waitFor(() => expect(calls.some((c) => c.key.startsWith("PATCH"))).toBe(true));
    expect(JSON.parse(calls.find((c) => c.key.startsWith("PATCH"))!.body as string)).toEqual({ department_id: null });
  });

  it("從引用來源連過來（?document=<id>）：直接開啟該文件的編輯面板（#64）", async () => {
    window.history.pushState({}, "", "/settings/knowledge?document=k-9");
    try {
      mockKnowledge(() => [doc()], options(), {
        "GET /api/v1/knowledge/documents/k-9": () =>
          jsonResponse({ success: true, data: doc({ id: "k-9", title: "差旅規定" }), meta: {} }),
      });
      render(<KnowledgeAdmin />);
      const form = await screen.findByRole("form", { name: "編輯文件" });
      expect(within(form).getByDisplayValue("差旅規定")).toBeInTheDocument();
    } finally {
      window.history.pushState({}, "", "/");
    }
  });

  it("沒有 knowledge.manage 時不理會 ?document=（不呼叫文件詳情）", async () => {
    permissions = [];
    window.history.pushState({}, "", "/settings/knowledge?document=k-9");
    try {
      const calls = mockKnowledge(() => [doc()]);
      render(<KnowledgeAdmin />);
      await screen.findByRole("table", { name: "知識庫文件" });
      expect(calls.some((c) => c.key === "GET /api/v1/knowledge/documents/k-9")).toBe(false);
    } finally {
      window.history.pushState({}, "", "/");
    }
  });

  it("停用、重試處理會呼叫對應端點", async () => {
    const calls = mockKnowledge(() => [doc({ processing_status: "failed", processing_error: "x" })], options(), {
      "PATCH /api/v1/knowledge/documents/k-1": () => jsonResponse({ success: true, data: doc({ status: "disabled" }), meta: {} }),
      "POST /api/v1/knowledge/documents/k-1/reprocess": () => jsonResponse({ success: true, data: doc(), meta: {} }),
    });
    const user = userEvent.setup();
    render(<KnowledgeAdmin />);
    await user.click(await screen.findByRole("button", { name: "停用 請假規章" }));
    await waitFor(() => expect(calls.some((c) => c.key.startsWith("PATCH"))).toBe(true));
    expect(JSON.parse(calls.find((c) => c.key.startsWith("PATCH"))!.body as string)).toEqual({ status: "disabled" });
    await user.click(await screen.findByRole("button", { name: "重試處理 請假規章" }));
    await waitFor(() => expect(calls.some((c) => c.key.endsWith("/reprocess"))).toBe(true));
  });

  it("刪除要先確認，說明向量會清除且無法復原；取消不送出", async () => {
    const calls = mockKnowledge(() => [doc()], options(), {
      "DELETE /api/v1/knowledge/documents/k-1": () => jsonResponse({ success: true, data: doc({ status: "deleted" }), meta: {} }),
    });
    const user = userEvent.setup();
    render(<KnowledgeAdmin />);
    await user.click(await screen.findByRole("button", { name: "刪除 請假規章" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("向量會一併清除");
    expect(dialog).toHaveTextContent("無法復原");
    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(calls.some((c) => c.key.startsWith("DELETE"))).toBe(false);

    await user.click(screen.getByRole("button", { name: "刪除 請假規章" }));
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "確定刪除" }));
    await waitFor(() => expect(calls.some((c) => c.key.startsWith("DELETE"))).toBe(true));
    expect(await screen.findByRole("status")).toHaveTextContent("已刪除");
  });

  it("有處理中的文件時定時重新整理，處理完就停；卸載後不再請求", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let current = [doc({ processing_status: "processing" })];
    const calls = mockKnowledge(() => current);
    const { unmount } = render(<KnowledgeAdmin pollMs={5000} />);
    await screen.findByText("處理中");
    const listCalls = () => calls.filter((c) => c.key === "GET /api/v1/knowledge/documents").length;
    expect(listCalls()).toBe(1);

    current = [doc({ processing_status: "ready" })];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    await waitFor(() => expect(listCalls()).toBe(2));
    await waitFor(() =>
      expect(within(screen.getByRole("table", { name: "知識庫文件" })).getByText("可用")).toBeInTheDocument(),
    );

    // 都處理完了，不再輪詢
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(listCalls()).toBe(2);

    // 卸載後清掉 timer
    current = [doc({ processing_status: "pending" })];
    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20000);
    });
    expect(listCalls()).toBe(2);
  });

  it("沒有 knowledge.manage：看不到上傳與列操作、分頁沒有知識庫", async () => {
    permissions = [];
    mockKnowledge(() => [doc()]);
    render(
      <>
        <AdminTabs />
        <KnowledgeAdmin />
      </>,
    );
    await screen.findByRole("table", { name: "知識庫文件" });
    expect(screen.queryByRole("button", { name: "上傳文件" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "刪除 請假規章" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "知識庫" })).not.toBeInTheDocument();
  });

  it("側欄：有 knowledge.manage 才有知識庫入口", () => {
    const labels = (codes: string[]) => filterNavByPermissions(NAV_ITEMS, codes).map((i) => i.label);
    expect(labels(["knowledge.manage"])).toContain("知識庫");
    expect(labels(["projects.read", "settings.manage"])).not.toContain("知識庫");
  });
});
