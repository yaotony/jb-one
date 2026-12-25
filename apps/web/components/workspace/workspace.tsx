"use client";

import type { Attachment, Conversation, Message, Project } from "@jb-one/shared-types";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { PageHeader } from "@/components/layout/page-header";
import { Copy } from "@/components/ui/copy";
import { Pill } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import {
  MESSAGE_PAGE_SIZE,
  createConversation,
  listConversations,
  listMessages,
  sendMessage,
  updateConversation,
  type WorkspaceClientOptions,
} from "@/lib/conversations-api";
import { describeFailure, getProject } from "@/lib/projects-api";
import { Composer } from "./composer";
import { ConversationList } from "./conversation-list";
import { MessageThread, type ThreadMessage } from "./message-thread";
import { ProgressPanel } from "./progress-panel";
import { CONVERSATION_STATUS } from "./workspace-format";

type Pane = "list" | "chat" | "progress";

const PANES: { id: Pane; label: string }[] = [
  { id: "list", label: "對話列表" },
  { id: "chat", label: "對話" },
  { id: "progress", label: "進度與產出" },
];

interface Thread {
  messages: ThreadMessage[];
  firstPage: number; // 目前載入到的最早一頁
  loading: boolean;
  loadingEarlier: boolean;
  error: string | null;
}

type LoadState =
  | { phase: "loading" }
  | { phase: "ready"; project: Project }
  | { phase: "error"; status: number | null; message: string };

let localSeq = 0;

const sent = (message: Message): ThreadMessage => ({ ...message, state: "sent" });

/** 最近有動靜的對話排前面（與後端列表排序一致）。 */
function byActivity(a: Conversation, b: Conversation): number {
  const ta = a.last_message_at ?? a.created_at;
  const tb = b.last_message_at ?? b.created_at;
  return tb.localeCompare(ta);
}

/**
 * AI 開發工作區（規格 7.3）：左欄對話列表、中欄訊息串與輸入框、右欄進度與產出。
 * 820px 以下單欄，用上方分段切換顯示哪一欄（`data-mobile-pane`）。這張票（#26）沒有 AI 回應。
 *
 * `renderProgress`：右欄內容的掛載點，給 #27 放任務進度與產出；不給就顯示空狀態。
 */
export function Workspace({
  projectId,
  clientOptions,
  renderProgress,
}: {
  projectId: string;
  clientOptions?: WorkspaceClientOptions;
  renderProgress?: (context: { project: Project; conversation: Conversation | null }) => ReactNode;
}) {
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [threads, setThreads] = useState<Record<string, Thread>>({});
  const [pane, setPane] = useState<Pane>("chat");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  // 已經開始載入訊息的對話（只在 effect 與事件裡讀寫）
  const requested = useRef(new Set<string>());

  const updateThread = useCallback((id: string, update: (thread: Thread) => Thread) => {
    setThreads((current) => {
      const thread = current[id] ?? { messages: [], firstPage: 1, loading: false, loadingEarlier: false, error: null };
      return { ...current, [id]: update(thread) };
    });
  }, []);

  // ---- 載入專案與對話列表 ----
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const [project, list] = await Promise.all([
        getProject(projectId, clientOptions),
        listConversations(projectId, { includeArchived: true }, clientOptions),
      ]);
      if (cancelled) return;
      if (!project.ok) {
        setState({
          phase: "error",
          status: project.kind === "http" ? project.status : null,
          message: describeFailure(project),
        });
        return;
      }
      if (!list.ok) {
        setState({ phase: "error", status: list.kind === "http" ? list.status : null, message: describeFailure(list) });
        return;
      }
      const sorted = [...list.data].sort(byActivity);
      setConversations(sorted);
      setSelectedId(sorted.find((c) => c.status !== "archived")?.id ?? sorted[0]?.id ?? null);
      if (sorted.length === 0) setPane("list");
      setState({ phase: "ready", project: project.data });
    })();
    return () => {
      cancelled = true;
    };
  }, [projectId, clientOptions]);

  // ---- 載入選定對話的訊息（先載最新一頁） ----
  useEffect(() => {
    if (!selectedId || requested.current.has(selectedId)) return;
    const id = selectedId;
    requested.current.add(id);
    updateThread(id, (t) => ({ ...t, loading: true, error: null }));
    void (async () => {
      const first = await listMessages(id, { page: 1, pageSize: MESSAGE_PAGE_SIZE }, clientOptions);
      if (!first.ok) {
        updateThread(id, (t) => ({ ...t, loading: false, error: describeFailure(first) }));
        return;
      }
      const total = Number(first.meta.total ?? first.data.length);
      const lastPage = Math.max(1, Math.ceil(total / MESSAGE_PAGE_SIZE));
      let page = first;
      if (lastPage > 1) {
        const latest = await listMessages(id, { page: lastPage, pageSize: MESSAGE_PAGE_SIZE }, clientOptions);
        if (latest.ok) page = latest;
      }
      const loaded = page === first ? 1 : lastPage;
      updateThread(id, (t) => ({
        ...t,
        loading: false,
        firstPage: loaded,
        // 載入期間可能已經有本機訊息（樂觀更新），接在伺服器訊息後面
        messages: [...page.data.map(sent), ...t.messages.filter((m) => m.state !== "sent")],
      }));
    })();
  }, [selectedId, clientOptions, updateThread]);

  const loadEarlier = async () => {
    if (!selectedId) return;
    const id = selectedId;
    const thread = threads[id];
    if (!thread || thread.firstPage <= 1) return;
    const page = thread.firstPage - 1;
    updateThread(id, (t) => ({ ...t, loadingEarlier: true }));
    const result = await listMessages(id, { page, pageSize: MESSAGE_PAGE_SIZE }, clientOptions);
    updateThread(id, (t) =>
      result.ok
        ? { ...t, loadingEarlier: false, firstPage: page, messages: [...result.data.map(sent), ...t.messages] }
        : { ...t, loadingEarlier: false, error: describeFailure(result) },
    );
  };

  // ---- 送訊息（樂觀更新、失敗重送） ----
  const deliver = async (conversationId: string, localId: string, content: string, attachments: Attachment[]) => {
    const result = await sendMessage(
      conversationId,
      { content, attachment_ids: attachments.map((a) => a.id) },
      clientOptions,
    );
    if (!result.ok) {
      const error = describeFailure(result);
      updateThread(conversationId, (t) => ({
        ...t,
        messages: t.messages.map((m) =>
          m.state !== "sent" && m.localId === localId ? { ...m, state: "failed", error } : m,
        ),
      }));
      return;
    }
    updateThread(conversationId, (t) => ({
      ...t,
      messages: t.messages.map((m) =>
        m.state !== "sent" && m.localId === localId ? { ...sent(result.data), localId } : m,
      ),
    }));
    setConversations((current) =>
      current
        .map((c) =>
          c.id === conversationId
            ? { ...c, last_message_at: result.data.created_at, message_count: c.message_count + 1 }
            : c,
        )
        .sort(byActivity),
    );
  };

  const send = (content: string, attachments: Attachment[]) => {
    if (!selectedId) return;
    localSeq += 1;
    const localId = `local-${localSeq}`;
    updateThread(selectedId, (t) => ({
      ...t,
      messages: [
        ...t.messages,
        { state: "sending", localId, content, attachments, created_at: new Date().toISOString() },
      ],
    }));
    void deliver(selectedId, localId, content, attachments);
  };

  const retry = (localId: string) => {
    if (!selectedId) return;
    const message = threads[selectedId]?.messages.find((m) => m.state === "failed" && m.localId === localId);
    if (!message || message.state === "sent") return;
    updateThread(selectedId, (t) => ({
      ...t,
      messages: t.messages.map((m) =>
        m.state !== "sent" && m.localId === localId ? { ...m, state: "sending", error: undefined } : m,
      ),
    }));
    void deliver(selectedId, localId, message.content, message.attachments);
  };

  const discard = (localId: string) => {
    if (!selectedId) return;
    updateThread(selectedId, (t) => ({
      ...t,
      messages: t.messages.filter((m) => m.state === "sent" || m.localId !== localId),
    }));
  };

  // ---- 對話：新增、改名、封存 ----
  const replaceConversation = (next: Conversation) =>
    setConversations((current) => current.map((c) => (c.id === next.id ? next : c)));

  const create = async (title: string) => {
    setBusy(true);
    setNotice(null);
    const result = await createConversation(projectId, title, clientOptions);
    setBusy(false);
    if (!result.ok) {
      setNotice(describeFailure(result));
      return false;
    }
    setConversations((current) => [result.data, ...current]);
    requested.current.add(result.data.id);
    setThreads((current) => ({
      ...current,
      [result.data.id]: { messages: [], firstPage: 1, loading: false, loadingEarlier: false, error: null },
    }));
    setSelectedId(result.data.id);
    setPane("chat");
    return true;
  };

  const rename = async (id: string, title: string) => {
    setBusy(true);
    setNotice(null);
    const result = await updateConversation(id, { title }, clientOptions);
    setBusy(false);
    if (!result.ok) {
      setNotice(describeFailure(result));
      return false;
    }
    replaceConversation(result.data);
    return true;
  };

  const toggleArchive = async (conversation: Conversation) => {
    setBusy(true);
    setNotice(null);
    const status = conversation.status === "archived" ? "open" : "archived";
    const result = await updateConversation(conversation.id, { status }, clientOptions);
    setBusy(false);
    if (!result.ok) setNotice(describeFailure(result));
    else replaceConversation(result.data);
  };

  const select = (id: string) => {
    setSelectedId(id);
    setPane("chat");
  };

  // ---- 畫面 ----
  if (state.phase === "loading") {
    return (
      <>
        <PageHeader title="AI 開發工作區" />
        <LoadingState label="正在載入工作區…" />
      </>
    );
  }

  if (state.phase === "error") {
    const notFound = state.status === 404;
    return (
      <>
        <PageHeader title="AI 開發工作區" />
        <ErrorState title={notFound ? "找不到這個專案" : "無法載入工作區"}>
          {notFound ? "專案不存在，或你不是它的成員、也不在管理範圍內。" : state.message}{" "}
          <Link href="/projects" className="text-ink-2 underline">
            回到專案列表
          </Link>
        </ErrorState>
      </>
    );
  }

  const { project } = state;
  const archivedProject = project.status === "archived";
  // 專案內容（對話、附件）：成員或管理者可寫；Auditor 等旁觀者唯讀（後端以權限碼與可見性再檢查一次）
  const canWrite = !archivedProject && (project.my_role !== null || project.can_write);
  const selected = conversations.find((c) => c.id === selectedId) ?? null;
  const thread = selectedId ? threads[selectedId] : undefined;
  const archivedConversation = selected?.status === "archived";
  const composerDisabledReason = archivedProject
    ? "專案已封存，不能再發言。"
    : archivedConversation
      ? "這段對話已封存，取消封存後才能發言。"
      : "你對這個專案只有檢視權限。";

  return (
    <>
      <PageHeader title="AI 開發工作區" description={`${project.name}：描述需求、附上文件，AI 會依序幫你整理。`} />
      <p className="-mt-3 mb-4 text-xs">
        <Link href={`/projects/${encodeURIComponent(project.id)}`} className="text-ink-2 underline">
          回到專案明細
        </Link>
      </p>
      {notice ? <ErrorState title="操作失敗" className="mb-4">{notice}</ErrorState> : null}

      <div className="ws-tabs" role="tablist" aria-label="切換欄位">
        {PANES.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            id={`ws-tab-${item.id}`}
            aria-selected={pane === item.id}
            aria-controls={`ws-pane-${item.id}`}
            onClick={() => setPane(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="ws" data-testid="workspace" data-mobile-pane={pane}>
        <ConversationList
          conversations={conversations}
          selectedId={selectedId}
          canWrite={canWrite}
          busy={busy}
          onSelect={select}
          onCreate={create}
          onRename={rename}
          onToggleArchive={(c) => void toggleArchive(c)}
        />

        <Copy paper="white" className="ws-chat-pane" id="ws-pane-chat" aria-labelledby="ws-chat-title">
          <div className="ws-head">
            <h2 id="ws-chat-title">{selected ? selected.title : "對話"}</h2>
            {selected ? (
              <Pill tone={CONVERSATION_STATUS[selected.status].tone}>{CONVERSATION_STATUS[selected.status].label}</Pill>
            ) : null}
          </div>
          {selected ? (
            <>
              {thread?.loading ? <LoadingState label="正在載入訊息…" className="p-4" /> : null}
              {thread?.error ? (
                <ErrorState title="無法載入訊息" className="m-4">
                  {thread.error}
                </ErrorState>
              ) : null}
              {!thread?.loading ? (
                <MessageThread
                  messages={thread?.messages ?? []}
                  hasEarlier={(thread?.firstPage ?? 1) > 1}
                  loadingEarlier={thread?.loadingEarlier ?? false}
                  onLoadEarlier={() => void loadEarlier()}
                  onRetry={retry}
                  onDiscard={discard}
                  clientOptions={clientOptions}
                />
              ) : null}
              {canWrite && !archivedConversation ? (
                <Composer
                  key={selected.id}
                  projectId={project.id}
                  conversationId={selected.id}
                  disabled={false}
                  clientOptions={clientOptions}
                  onSend={send}
                />
              ) : (
                <p className="border-t border-dashed border-rule p-3 text-xs text-ink-3">{composerDisabledReason}</p>
              )}
            </>
          ) : (
            <p className="m-auto p-6 text-center text-ink-3">
              {canWrite ? "在左欄新增一段對話，開始描述你想做的系統。" : "這個專案還沒有對話。"}
            </p>
          )}
        </Copy>

        <ProgressPanel conversation={selected}>{renderProgress?.({ project, conversation: selected })}</ProgressPanel>
      </div>
    </>
  );
}
