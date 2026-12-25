import type { Attachment, Conversation, Message, Project } from "@jb-one/shared-types";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ProgressHandler, WorkspaceClientOptions } from "@/lib/conversations-api";
import { jsonResponse } from "@/test/helpers";
import { clientOptions, errorBody, makeProject, ok } from "@/test/project-fixtures";
import { makeAttachment, makeConversation, makeMessage } from "@/test/workspace-fixtures";
import { Workspace } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

interface World {
  project: Project;
  conversations: Conversation[];
  messages: Record<string, Message[]>;
  calls: { method: string; path: string; body: unknown }[];
  /** 接下來幾次送訊息要失敗 */
  failSends: number;
  /** 已上傳的附件（送訊息時依 id 帶回） */
  attachments: Record<string, Attachment>;
}

const newWorld = (overrides: Partial<World> = {}): World => ({
  project: makeProject(),
  conversations: [
    makeConversation(),
    makeConversation({
      id: "c-2",
      title: "報表需求",
      status: "waiting_user",
      last_message_at: "2026-12-23T05:00:00Z",
      message_count: 0,
    }),
    makeConversation({ id: "c-3", title: "舊的討論", status: "archived", last_message_at: "2026-12-01T05:00:00Z" }),
  ],
  messages: {
    "c-1": [
      makeMessage(),
      makeMessage({
        id: "m-2",
        is_mine: false,
        author: { id: "u-2", employee_no: "E002", username: "bob" },
        content: "我補充一下：要能看剩餘天數",
        attachments: [makeAttachment({ message_id: "m-2" })],
        created_at: "2026-12-24T02:05:00Z",
      }),
      makeMessage({
        id: "m-3",
        role: "agent",
        agent_code: "A02",
        author: null,
        is_mine: false,
        content: "收到，我先整理需求。",
        created_at: "2026-12-24T02:06:00Z",
      }),
    ],
  },
  calls: [],
  failSends: 0,
  attachments: {},
  ...overrides,
});

let serverSeq = 0;

/** 假後端：依 method＋path 回應並記錄呼叫。 */
function fakeBackend(world: World) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input));
    const path = url.pathname;
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    world.calls.push({ method, path, body });

    if (path === "/api/v1/projects/p-1" && method === "GET") return jsonResponse(ok(world.project));
    if (path === "/api/v1/projects/p-1/conversations" && method === "GET") {
      return jsonResponse({ success: true, data: world.conversations, meta: { page: 1, page_size: 100, total: world.conversations.length } });
    }
    if (path === "/api/v1/projects/p-1/conversations" && method === "POST") {
      const created = makeConversation({ id: "c-new", title: body.title, last_message_at: null, message_count: 0, created_at: "2026-12-25T01:00:00Z" });
      world.conversations = [created, ...world.conversations];
      return jsonResponse(ok(created), 201);
    }
    const patchMatch = /^\/api\/v1\/conversations\/([^/]+)$/.exec(path);
    if (patchMatch && method === "PATCH") {
      const current = world.conversations.find((c) => c.id === patchMatch[1])!;
      const next = { ...current, ...body };
      world.conversations = world.conversations.map((c) => (c.id === next.id ? next : c));
      return jsonResponse(ok(next));
    }
    const messagesMatch = /^\/api\/v1\/conversations\/([^/]+)\/messages$/.exec(path);
    if (messagesMatch && method === "GET") {
      const items = world.messages[messagesMatch[1]!] ?? [];
      return jsonResponse({ success: true, data: items, meta: { page: 1, page_size: 100, total: items.length } });
    }
    if (messagesMatch && method === "POST") {
      if (world.failSends > 0) {
        world.failSends -= 1;
        return jsonResponse(errorBody("INTERNAL_ERROR", "伺服器暫時無法處理"), 500);
      }
      serverSeq += 1;
      const created = makeMessage({
        id: `m-server-${serverSeq}`,
        conversation_id: messagesMatch[1],
        content: body.content,
        attachments: (body.attachment_ids as string[]).map((id) => ({
          ...(world.attachments[id] ?? makeAttachment({ id })),
          message_id: `m-server-${serverSeq}`,
        })),
        created_at: "2026-12-25T03:00:00Z",
      });
      world.messages[messagesMatch[1]!] = [...(world.messages[messagesMatch[1]!] ?? []), created];
      return jsonResponse(ok(created), 201);
    }
    return jsonResponse(errorBody("NOT_FOUND", "找不到請求的資源"), 404);
  }) as unknown as typeof fetch;
}

/** 可控制的上傳：測試決定何時回報進度、成功或失敗。 */
function controlledUploads() {
  const pending: {
    file: File;
    onProgress: ProgressHandler;
    resolve: (response: Response) => void;
  }[] = [];
  const uploadFetch = (onProgress: ProgressHandler) =>
    ((_input: RequestInfo | URL, init?: RequestInit) =>
      new Promise<Response>((resolve) => {
        const file = (init?.body as FormData).get("file") as File;
        pending.push({ file, onProgress, resolve });
      })) as typeof fetch;
  return { pending, uploadFetch };
}

function renderWorkspace(world: World, extra: Partial<WorkspaceClientOptions> = {}) {
  const options: WorkspaceClientOptions = { ...clientOptions(fakeBackend(world)), ...extra };
  return render(<Workspace projectId="p-1" clientOptions={options} />);
}

async function ready() {
  await screen.findByRole("heading", { level: 1, name: "AI 開發工作區" });
  await screen.findByText("幫我做一套請假系統");
}

describe("Workspace 三欄", () => {
  it("渲染左欄對話列表、中欄訊息串與輸入框、右欄進度空狀態", async () => {
    renderWorkspace(newWorld());
    await ready();

    const layout = screen.getByTestId("workspace");
    expect(layout).toHaveClass("ws");
    expect(within(layout).getByRole("region", { name: "對話" })).toHaveClass("ws-list-pane");
    expect(within(layout).getByRole("region", { name: "請假流程需求" })).toHaveClass("ws-chat-pane");
    const progress = within(layout).getByRole("region", { name: "進度與產出" });
    expect(progress).toHaveClass("ws-progress");
    expect(progress).toHaveAttribute("data-paper", "yellow");
    expect(within(progress).getByText("送出需求後會在這裡看到 AI 的進度")).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "輸入訊息" })).toBeInTheDocument();
  });

  it("左欄顯示狀態 pill、最後更新，第一個未封存的對話被選取", async () => {
    renderWorkspace(newWorld());
    await ready();

    const list = screen.getByRole("list", { name: "對話列表" });
    const items = within(list).getAllByRole("button");
    expect(items.map((b) => b.querySelector(".t")?.textContent)).toEqual(["請假流程需求", "報表需求", "舊的討論"]);
    expect(within(items[0]!).getByText("進行中")).toHaveAttribute("data-tone", "info");
    expect(within(items[1]!).getByText("等你回覆")).toHaveAttribute("data-tone", "warn");
    expect(within(items[2]!).getByText("已封存")).toHaveAttribute("data-tone", "gray");
    expect(items[0]).toHaveAttribute("aria-current", "true");
    expect(within(items[0]!).getByText("1 則")).toBeInTheDocument();
    expect(items[0]!.querySelector("time")).toHaveAttribute("dateTime", "2026-12-24T02:00:00Z");
  });

  it("訊息標示我／同事／Agent，附件顯示 chip 與摘要", async () => {
    renderWorkspace(newWorld());
    await ready();

    const mine = screen.getByRole("article", { name: "我的訊息" });
    expect(mine).toHaveAttribute("data-from", "me");
    const colleague = screen.getByRole("article", { name: "bob的訊息" });
    expect(colleague).toHaveAttribute("data-from", "colleague");
    expect(within(colleague).getByRole("button", { name: "下載 需求說明.pdf" })).toBeInTheDocument();
    expect(within(colleague).getByTestId("attachment-excerpt")).toHaveTextContent("特休需提前三天申請");
    const agent = screen.getByRole("article", { name: "Agent A02的訊息" });
    expect(agent).toHaveAttribute("data-from", "agent");
    expect(agent.querySelector("time")).toHaveAttribute("dateTime", "2026-12-24T02:06:00Z");
  });

  it("新增對話後選取它；改名與封存呼叫 PATCH", async () => {
    const world = newWorld();
    renderWorkspace(world);
    await ready();

    await userEvent.click(screen.getByRole("button", { name: "新增對話" }));
    await userEvent.type(screen.getByLabelText("對話標題"), "權限需求");
    await userEvent.click(screen.getByRole("button", { name: "建立" }));
    expect(await screen.findByRole("region", { name: "權限需求" })).toBeInTheDocument();
    expect(world.calls).toContainEqual({ method: "POST", path: "/api/v1/projects/p-1/conversations", body: { title: "權限需求" } });

    await userEvent.click(screen.getByRole("button", { name: "重新命名" }));
    const input = screen.getByLabelText("新標題");
    await userEvent.clear(input);
    await userEvent.type(input, "權限與角色");
    await userEvent.click(screen.getByRole("button", { name: "儲存" }));
    expect(await screen.findByRole("region", { name: "權限與角色" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "封存對話" }));
    expect(await screen.findByText("這段對話已封存，取消封存後才能發言。")).toBeInTheDocument();
    expect(world.calls.filter((c) => c.method === "PATCH").map((c) => c.body)).toEqual([
      { title: "權限與角色" },
      { status: "archived" },
    ]);
  });

  it("Auditor（不是成員、不能寫）看得到訊息但沒有輸入框與新增按鈕", async () => {
    renderWorkspace(newWorld({ project: makeProject({ my_role: null, can_write: false }) }));
    await ready();
    expect(screen.queryByRole("form", { name: "輸入訊息" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "新增對話" })).not.toBeInTheDocument();
    expect(screen.getByText("你對這個專案只有檢視權限。")).toBeInTheDocument();
  });

  it("看不到的專案顯示找不到", async () => {
    const world = newWorld();
    const backend = vi.fn(async () => jsonResponse(errorBody("NOT_FOUND", "找不到這個專案"), 404)) as unknown as typeof fetch;
    render(<Workspace projectId="p-1" clientOptions={clientOptions(backend)} />);
    expect(await screen.findByText("找不到這個專案")).toBeInTheDocument();
    expect(world.calls).toEqual([]);
  });
});

describe("送訊息", () => {
  it("Enter 送出：立刻樂觀顯示，成功後換成伺服器訊息；Shift+Enter 換行不送出", async () => {
    const world = newWorld();
    renderWorkspace(world);
    await ready();

    const box = screen.getByLabelText("訊息內容");
    await userEvent.type(box, "第一行{Shift>}{Enter}{/Shift}第二行");
    expect(box).toHaveValue("第一行\n第二行");
    expect(world.calls.some((c) => c.method === "POST" && c.path.endsWith("/messages"))).toBe(false);

    await userEvent.type(box, "{Enter}");
    expect(box).toHaveValue("");
    const article = await screen.findByText("第一行\n第二行", { normalizer: (s) => s });
    await waitFor(() => expect(article.closest("article")).toHaveAttribute("data-state", "sent"));
    expect(world.calls.find((c) => c.method === "POST" && c.path === "/api/v1/conversations/c-1/messages")?.body).toEqual({
      content: "第一行\n第二行",
      attachment_ids: [],
    });
  });

  it("送出失敗標示「重送」，按下後再送一次並成功", async () => {
    const world = newWorld({ failSends: 1 });
    renderWorkspace(world);
    await ready();

    await userEvent.type(screen.getByLabelText("訊息內容"), "要能匯出 Excel{Enter}");
    const bubble = await screen.findByText("要能匯出 Excel");
    const article = bubble.closest("article")!;
    await waitFor(() => expect(article).toHaveAttribute("data-state", "failed"));
    expect(within(article).getByRole("alert")).toHaveTextContent("送出失敗：伺服器暫時無法處理");

    await userEvent.click(within(article).getByRole("button", { name: "重送" }));
    await waitFor(() => expect(screen.getByText("要能匯出 Excel").closest("article")).toHaveAttribute("data-state", "sent"));
    expect(world.calls.filter((c) => c.method === "POST" && c.path.endsWith("/messages"))).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "重送" })).not.toBeInTheDocument();
  });

  it("樂觀顯示期間標示傳送中", async () => {
    const world = newWorld();
    let release: () => void = () => {};
    const base = fakeBackend(world);
    const slow = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") await new Promise<void>((r) => (release = r));
      return base(input, init);
    }) as unknown as typeof fetch;
    render(<Workspace projectId="p-1" clientOptions={clientOptions(slow)} />);
    await ready();

    await userEvent.type(screen.getByLabelText("訊息內容"), "等一下{Enter}");
    const article = screen.getByText("等一下").closest("article")!;
    expect(article).toHaveAttribute("data-state", "sending");
    expect(article).toHaveTextContent("傳送中…");
    await act(async () => release());
    await waitFor(() => expect(article).toHaveAttribute("data-state", "sent"));
  });
});

describe("附件上傳", () => {
  it("選檔後顯示進度，完成後隨訊息送出 attachment_ids", async () => {
    const world = newWorld();
    const uploads = controlledUploads();
    renderWorkspace(world, { uploadFetch: uploads.uploadFetch });
    await ready();

    const file = new File(["%PDF-1.4 sample"], "規格.pdf", { type: "application/pdf" });
    await userEvent.upload(screen.getByTestId("composer-file-input"), file);
    await waitFor(() => expect(uploads.pending).toHaveLength(1));
    expect(uploads.pending[0]!.file.name).toBe("規格.pdf");

    act(() => uploads.pending[0]!.onProgress(40));
    const bar = screen.getByRole("progressbar", { name: "規格.pdf 上傳進度" });
    expect(bar).toHaveAttribute("aria-valuenow", "40");
    expect(screen.getByRole("button", { name: "送出" })).toBeDisabled();

    const uploaded = makeAttachment({ id: "a-new", filename: "規格.pdf" });
    world.attachments["a-new"] = uploaded;
    await act(async () => uploads.pending[0]!.resolve(jsonResponse(ok(uploaded), 201)));
    expect(await screen.findByText("已上傳，送出訊息時一起附上。")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "送出" }));
    await waitFor(() =>
      expect(world.calls.find((c) => c.method === "POST" && c.path.endsWith("/messages"))?.body).toEqual({
        content: "",
        attachment_ids: ["a-new"],
      }),
    );
    expect(await screen.findByRole("button", { name: "下載 規格.pdf" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "附件" })).not.toBeInTheDocument();
  });

  it("拖放檔案也會上傳；失敗可重試", async () => {
    const uploads = controlledUploads();
    renderWorkspace(newWorld(), { uploadFetch: uploads.uploadFetch });
    await ready();

    const file = new File(["hello"], "notes.txt", { type: "text/plain" });
    fireEvent.drop(screen.getByRole("form", { name: "輸入訊息" }), { dataTransfer: { files: [file] } });
    await waitFor(() => expect(uploads.pending).toHaveLength(1));
    await act(async () =>
      uploads.pending[0]!.resolve(jsonResponse(errorBody("VALIDATION_ERROR", "檔案內容和副檔名不符"), 422)),
    );
    expect(await screen.findByText("上傳失敗：檔案內容和副檔名不符")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "重試" }));
    await waitFor(() => expect(uploads.pending).toHaveLength(2));
    await act(async () => uploads.pending[1]!.resolve(jsonResponse(ok(makeAttachment({ id: "a-2", filename: "notes.txt" })), 201)));
    expect(await screen.findByText("已上傳，送出訊息時一起附上。")).toBeInTheDocument();
  });

  it("白名單外或超過 20 MB 的檔案不送出上傳，直接標示原因", async () => {
    const uploads = controlledUploads();
    renderWorkspace(newWorld(), { uploadFetch: uploads.uploadFetch });
    await ready();

    const exe = new File(["MZ"], "tool.exe", { type: "application/octet-stream" });
    const big = new File(["x"], "big.pdf", { type: "application/pdf" });
    Object.defineProperty(big, "size", { value: 20 * 1024 * 1024 + 1 });
    fireEvent.drop(screen.getByRole("form", { name: "輸入訊息" }), { dataTransfer: { files: [exe, big] } });

    expect(await screen.findByText(/上傳失敗：不支援這種檔案類型/)).toBeInTheDocument();
    expect(screen.getByText(/上傳失敗：檔案超過 20 MB 上限/)).toBeInTheDocument();
    expect(uploads.pending).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "重試" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "移除 tool.exe" }));
    expect(screen.queryByText("tool.exe")).not.toBeInTheDocument();
  });
});

describe("手機寬度（< 820px）", () => {
  it("單欄分段切換：tab 的 aria-selected 與 data-mobile-pane 同步，選對話後切到對話欄", async () => {
    renderWorkspace(newWorld());
    await ready();

    const layout = screen.getByTestId("workspace");
    const tabs = screen.getByRole("tablist", { name: "切換欄位" });
    expect(tabs).toHaveClass("ws-tabs");
    expect(layout).toHaveAttribute("data-mobile-pane", "chat");
    expect(within(tabs).getByRole("tab", { name: "對話" })).toHaveAttribute("aria-selected", "true");

    await userEvent.click(within(tabs).getByRole("tab", { name: "對話列表" }));
    expect(layout).toHaveAttribute("data-mobile-pane", "list");
    expect(within(tabs).getByRole("tab", { name: "對話列表" })).toHaveAttribute("aria-selected", "true");
    expect(within(tabs).getByRole("tab", { name: "對話列表" })).toHaveAttribute("aria-controls", "ws-pane-list");
    expect(document.getElementById("ws-pane-list")).toHaveClass("ws-list-pane");

    await userEvent.click(within(tabs).getByRole("tab", { name: "進度與產出" }));
    expect(layout).toHaveAttribute("data-mobile-pane", "progress");
    expect(document.getElementById("ws-pane-progress")).toHaveClass("ws-progress");

    await userEvent.click(within(tabs).getByRole("tab", { name: "對話列表" }));
    await userEvent.click(screen.getByRole("button", { name: /報表需求/ }));
    expect(layout).toHaveAttribute("data-mobile-pane", "chat");
  });
});

describe("右欄掛載點", () => {
  it("renderProgress 有內容時取代空狀態", async () => {
    const options = clientOptions(fakeBackend(newWorld()));
    render(
      <Workspace
        projectId="p-1"
        clientOptions={options}
        renderProgress={({ conversation }) => <p>任務進度：{conversation?.title}</p>}
      />,
    );
    await ready();
    expect(screen.getByText("任務進度：請假流程需求")).toBeInTheDocument();
    expect(screen.queryByTestId("progress-empty")).not.toBeInTheDocument();
  });
});
