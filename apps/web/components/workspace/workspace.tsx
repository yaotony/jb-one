"use client";

import type {
  AgentTask,
  Attachment,
  Conversation,
  Message,
  Project,
  SpecificationItem,
  TaskEvent,
} from "@jb-one/shared-types";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { useAuth } from "@/components/auth/auth-provider";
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
import {
  cancelTask,
  generate,
  getTask,
  handoverTask,
  listSpecifications,
  retryTask,
  subscribeProjectEvents,
} from "@/lib/tasks-api";
import { Composer } from "./composer";
import { ConversationList } from "./conversation-list";
import { MessageThread, type ThreadMessage } from "./message-thread";
import type { DeployEventRef } from "./code-stages";
import { ProgressPanel } from "./progress-panel";
import type { TaskActions } from "./task-controls";
import { applyConfirmed } from "./document-preview";
import { ProjectSummary } from "./project-summary";
import { CODE_STAGES, isAwaitingDocuments, isAwaitingMerge, isContractConfirmed } from "./task-format";
import { TaskProgress, waitingContract, type TaskView } from "./task-progress";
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

const ACTIVE_TASK = new Set(["queued", "running", "waiting_user"]);
/** 只有附件、沒有文字時送給 Agent 的需求 */
const ATTACHMENT_ONLY_REQUEST = "請依附件內容整理需求";

/** 右欄掛載點拿到的內容：專案、目前對話、它最新的任務與產出文件。 */
export interface ProgressContext {
  project: Project;
  conversation: Conversation | null;
  task: TaskView | null;
  documents: SpecificationItem[];
}

function upsertDocument(list: SpecificationItem[], doc: SpecificationItem): SpecificationItem[] {
  const rest = list.filter((d) => d.document_type !== doc.document_type);
  return [...rest, doc].sort((a, b) => DOC_ORDER.indexOf(a.document_type) - DOC_ORDER.indexOf(b.document_type));
}

const DOC_ORDER = ["prd", "srs", "user_stories", "acceptance_criteria", "business_rules", "structured", "service_contract"];

/** task.status 帶的排隊位置（#29）寫回 `result.queue_position`。 */
function withQueuePosition(task: AgentTask, position: number | null | undefined): AgentTask["result"] {
  if (position === undefined) return task.result;
  const rest = { ...(task.result ?? {}) };
  delete rest.queue_position;
  if (position === null) return Object.keys(rest).length ? rest : null;
  return { ...rest, queue_position: position };
}

/** 父任務轉 waiting_user 帶 waiting_reason／missing_secrets（等待憑證，P4-f #54）；離開等待就清掉。 */
function withWaiting(
  result: AgentTask["result"],
  payload: { status: string; waiting_reason?: string | null; missing_secrets?: string[] },
): AgentTask["result"] {
  const rest = { ...(result ?? {}) };
  if (payload.status !== "waiting_user") {
    if (rest.waiting_reason !== "secrets") return result;
    delete rest.waiting_reason;
    delete rest.missing_secrets;
    return Object.keys(rest).length ? rest : null;
  }
  if (payload.waiting_reason !== "secrets") return result;
  return { ...rest, waiting_reason: "secrets", missing_secrets: payload.missing_secrets ?? [] };
}

/** 任務控制的操作者：Workspace 預設取自登入資訊（`/auth/me`），測試可直接給。 */
export interface TaskViewer {
  id: string;
  permissions: string[];
}

type TaskActionKind = "cancel" | "retry" | "handover";

function patchChild(task: AgentTask, childId: string, patch: Partial<AgentTask>): AgentTask {
  return { ...task, children: task.children.map((c) => (c.id === childId ? { ...c, ...patch } : c)) };
}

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
 * 送出需求走 `POST /ai/generate`（#27）：後端寫入使用者訊息並建立任務；這段對話已有進行中的任務時，
 * 改成一般訊息（補充）。進度由 SSE（`/projects/{id}/events`，一次性 ticket）即時更新：
 * `message.created` 補進中欄、`document.created` 更新產出文件、其餘更新右欄工單。
 *
 * `renderProgress`：右欄內容的掛載點；不給就用 `TaskProgress`（工單、細項、Token、產出文件）。
 *
 * 任務控制（#29）：發起人或有 `ai.tasks.manage` 可取消、重新執行；有 `ai.tasks.manage` 可人工接管。
 * `viewer` 不給時取自登入資訊。
 */
export function Workspace({
  projectId,
  clientOptions,
  renderProgress,
  viewer,
}: {
  projectId: string;
  clientOptions?: WorkspaceClientOptions;
  renderProgress?: (context: ProgressContext) => ReactNode;
  viewer?: TaskViewer | null;
}) {
  const { me } = useAuth();
  const actor: TaskViewer | null = viewer !== undefined ? viewer : me;
  const [pendingAction, setPendingAction] = useState<TaskActionKind | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [state, setState] = useState<LoadState>({ phase: "loading" });
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [threads, setThreads] = useState<Record<string, Thread>>({});
  const [pane, setPane] = useState<Pane>("chat");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  // 已經開始載入訊息的對話（只在 effect 與事件裡讀寫）
  const requested = useRef(new Set<string>());
  // 每段對話最新的任務與產出文件
  const [taskViews, setTaskViews] = useState<Record<string, TaskView>>({});
  const [documents, setDocuments] = useState<Record<string, SpecificationItem[]>>({});
  // 任務完成後 Agent 會更新專案摘要：遞增讓右欄重新載入（#28）
  const [summaryKey, setSummaryKey] = useState(0);
  // 事件處理器與送訊息時讀最新的任務狀態（effect 裡同步，不在 render 時寫 ref）
  const taskViewsRef = useRef(taskViews);
  useEffect(() => {
    taskViewsRef.current = taskViews;
  }, [taskViews]);
  const progressRequested = useRef(new Set<string>());
  // 失敗重送時要帶回原本的 reply_to_task_id（合約修改意見）
  const replyTargets = useRef(new Map<string, string>());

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

  // ---- 任務進度：對話最新的任務＋產出文件（重新整理後從 API 還原） ----
  const loadProgress = useCallback(
    async (conversationId: string, taskId: string | null) => {
      if (progressRequested.current.has(conversationId)) return;
      progressRequested.current.add(conversationId);
      const [task, docs] = await Promise.all([
        taskId ? getTask(taskId, clientOptions) : Promise.resolve(null),
        listSpecifications(projectId, conversationId, clientOptions),
      ]);
      if (task?.ok) {
        setTaskViews((current) =>
          current[conversationId] ? current : { ...current, [conversationId]: { task: task.data, lastStep: null } },
        );
      }
      if (docs.ok) {
        setDocuments((current) => ({
          ...current,
          [conversationId]: docs.data.reduce(upsertDocument, current[conversationId] ?? []),
        }));
      }
    },
    [projectId, clientOptions],
  );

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
      const latestTaskId = [...page.data].reverse().find((m) => m.task_id)?.task_id ?? null;
      void loadProgress(id, latestTaskId);
      updateThread(id, (t) => ({
        ...t,
        loading: false,
        firstPage: loaded,
        // 載入期間可能已經有本機訊息（樂觀更新），接在伺服器訊息後面
        messages: [...page.data.map(sent), ...t.messages.filter((m) => m.state !== "sent")],
      }));
    })();
  }, [selectedId, clientOptions, updateThread, loadProgress]);

  // 重抓這段對話的產出文件：REQUIREMENTS.json（structured）後端不推 document.created（#162）
  const reloadDocuments = useCallback(
    async (conversationId: string) => {
      const docs = await listSpecifications(projectId, conversationId, clientOptions);
      if (!docs.ok) return;
      setDocuments((current) => ({
        ...current,
        [conversationId]: docs.data.reduce(upsertDocument, current[conversationId] ?? []),
      }));
    },
    [projectId, clientOptions],
  );

  const setTask = useCallback((conversationId: string, task: AgentTask) => {
    setTaskViews((current) => ({
      ...current,
      [conversationId]: { ...current[conversationId], task, lastStep: null },
    }));
  }, []);

  // ---- SSE：整個專案的任務事件 ----
  const handleEvent = useCallback(
    (event: TaskEvent) => {
      const views = taskViewsRef.current;
      const conversationOfTask = (taskId: string) =>
        Object.keys(views).find((id) => {
          const task = views[id]!.task;
          return task.id === taskId || task.children.some((c) => c.id === taskId);
        });
      const updateView = (conversationId: string | undefined, update: (view: TaskView) => TaskView) => {
        if (!conversationId) return;
        setTaskViews((current) => {
          const view = current[conversationId];
          return view ? { ...current, [conversationId]: update(view) } : current;
        });
      };

      switch (event.event_type) {
        case "message.created": {
          const message = event.payload.message;
          const id = message.conversation_id;
          setThreads((current) => {
            const thread = current[id];
            if (!thread || thread.messages.some((m) => m.state === "sent" && m.id === message.id)) return current;
            return { ...current, [id]: { ...thread, messages: [...thread.messages, sent(message)] } };
          });
          setConversations((current) =>
            current
              .map((c) =>
                c.id === id && c.last_message_at !== message.created_at
                  ? { ...c, last_message_at: message.created_at, message_count: c.message_count + 1 }
                  : c,
              )
              .sort(byActivity),
          );
          break;
        }
        case "task.status": {
          const payload = event.payload;
          if (payload.parent_task_id !== null) {
            // 子任務轉 waiting_user 時帶 Agent 的釐清問題（#28）
            // P4-d：等待確認服務合約時帶 waiting_reason、contract_id
            const extra: Record<string, unknown> = {};
            if (payload.questions?.length) extra.questions = payload.questions;
            if (payload.waiting_reason) extra.waiting_reason = payload.waiting_reason;
            if (payload.contract_id) extra.contract_id = payload.contract_id;
            if (payload.missing_secrets) extra.missing_secrets = payload.missing_secrets;
            updateView(conversationOfTask(payload.task_id), (view) => ({
              ...view,
              task: patchChild(view.task, payload.task_id, {
                status: payload.status,
                error: payload.error,
                ...(Object.keys(extra).length
                  ? { result: { ...(view.task.children.find((c) => c.id === payload.task_id)?.result ?? {}), ...extra } }
                  : {}),
              }),
            }));
            break;
          }
          const conversationId = payload.conversation_id ?? conversationOfTask(payload.task_id);
          if (!conversationId) break;
          const known = views[conversationId]?.task.id === payload.task_id;
          // 確認文件閘門（#86）：需求文件做完停在 waiting_user。清單要含全部六份，閘門才數得到（#162）
          const gateReached = payload.status === "waiting_user" && payload.waiting_reason === "confirm_documents";
          if (gateReached) void reloadDocuments(conversationId);
          if (known) {
            updateView(conversationId, (view) => ({
              ...view,
              task: {
                ...view.task,
                status: payload.status,
                error: payload.error,
                result: withWaiting(withQueuePosition(view.task, payload.queue_position), payload),
              },
            }));
            // 別人確認了服務合約（waiting_user → queued，#52）：事件不帶 result，重抓任務才知道
            // 合約已確認、這個任務不再算進行中
            // 程式碼階段做完、建置通過待合併（running → queued，#53）：同樣事件不帶 result，重抓才有 PR 與建置清單
            const before = views[conversationId]?.task;
            const holdAfterCode =
              payload.status === "queued" &&
              before?.status === "running" &&
              before.children.some((c) => CODE_STAGES.includes(c.stage ?? "") && c.implemented);
            // 到達確認文件閘門時事件也不帶 result（文件清單與版本），重抓才有
            if ((payload.status === "queued" && before?.status === "waiting_user") || holdAfterCode || gateReached) {
              void getTask(payload.task_id, clientOptions).then((result) => {
                if (result.ok) setTask(conversationId, result.data);
              });
            }
          } else {
            void getTask(payload.task_id, clientOptions).then((result) => {
              if (result.ok) setTask(conversationId, result.data);
            });
          }
          // 對話狀態：完成 → completed；等待釐清 → waiting_user；回覆後接續 → open（#28）
          const nextStatus =
            payload.status === "succeeded"
              ? "completed"
              : payload.status === "waiting_user"
                ? "waiting_user"
                : payload.status === "running" || payload.status === "queued"
                  ? "open"
                  : null;
          if (nextStatus) {
            setConversations((current) =>
              current.map((c) =>
                c.id === conversationId &&
                c.status !== "archived" &&
                (nextStatus !== "open" || c.status === "waiting_user")
                  ? { ...c, status: nextStatus }
                  : c,
              ),
            );
          }
          if (payload.status === "succeeded") setSummaryKey((key) => key + 1);
          break;
        }
        case "stage.started":
        case "stage.completed":
        case "stage.failed": {
          const payload = event.payload;
          updateView(payload.conversation_id ?? conversationOfTask(payload.task_id), (view) => ({
            ...view,
            lastStep: event.event_type === "stage.started" ? null : view.lastStep,
            steps: event.event_type === "stage.started" && payload.steps?.length ? payload.steps : view.steps,
            stepsStage: event.event_type === "stage.started" && payload.steps?.length ? payload.stage : view.stepsStage,
            task: patchChild(view.task, payload.task_id, {
              status: payload.status,
              error: payload.error,
              // stage.completed 帶這個階段的 result（例如自動化流程草稿），不用重新整理就能顯示（#162）
              ...(payload.result ? { result: payload.result } : {}),
            }),
          }));
          break;
        }
        case "artifact.created": {
          // 產出卡（#86）：寫進對應子任務的 result.artifact，右欄的產出卡由它組成
          const payload = event.payload;
          updateView(payload.conversation_id ?? conversationOfTask(payload.task_id), (view) => ({
            ...view,
            task: patchChild(view.task, payload.task_id, {
              result: {
                ...(view.task.children.find((c) => c.id === payload.task_id)?.result ?? {}),
                artifact: payload.artifact,
              },
            }),
          }));
          break;
        }
        case "usage.updated": {
          const payload = event.payload;
          updateView(conversationOfTask(payload.parent_task_id), (view) => ({
            ...view,
            lastStep: payload.step,
            task: {
              ...view.task,
              // 這次呼叫的 Token 與成本加到該階段（右欄逐階段顯示）
              children: view.task.children.map((c) =>
                c.id === payload.task_id
                  ? {
                      ...c,
                      usage: {
                        input_tokens: c.usage.input_tokens + payload.input_tokens,
                        output_tokens: c.usage.output_tokens + payload.output_tokens,
                        cost_twd: c.usage.cost_twd + payload.cost_twd,
                      },
                    }
                  : c,
              ),
              usage: {
                input_tokens: payload.total_input_tokens,
                output_tokens: payload.total_output_tokens,
                cost_twd: payload.total_cost_twd,
              },
            },
          }));
          break;
        }
        case "pr.opened": {
          const payload = event.payload;
          updateView(conversationOfTask(payload.task_id), (view) => ({
            ...view,
            pullRequests: [
              ...(view.pullRequests ?? []).filter((p) => p.service !== payload.service),
              {
                service: payload.service,
                stage: payload.stage,
                pr_number: payload.pr_number,
                pr_url: payload.pr_url,
                branch: payload.branch,
              },
            ],
          }));
          break;
        }
        case "build.started":
        case "build.check":
        case "build.completed":
        case "build.failed": {
          // 手動建置沒有 task_id，不屬於任何工單；Agent 觸發的帶後端／前端子任務 id
          if (!event.task_id) break;
          const build = event.payload.build;
          const status =
            event.event_type === "build.check" ? (build.status === "building" ? "checking" : build.status) : build.status;
          updateView(conversationOfTask(event.task_id), (view) => {
            const list = view.builds ?? [];
            const next = {
              build_id: build.build_id,
              service_id: build.service_id,
              service_name: build.service_name,
              status,
              attempt: build.attempt,
              error_message: build.error_message,
            };
            return {
              ...view,
              builds: list.some((b) => b.build_id === build.build_id)
                ? list.map((b) => (b.build_id === build.build_id ? next : b))
                : [...list, next],
            };
          });
          break;
        }
        case "pr.merged": {
          const payload = event.payload;
          updateView(conversationOfTask(payload.task_id), (view) => ({
            ...view,
            mergedPullRequests: [
              ...(view.mergedPullRequests ?? []).filter(
                (p) => !(p.service === payload.service && p.pr_number === payload.pr_number),
              ),
              {
                service: payload.service,
                pr_number: payload.pr_number,
                pr_url: payload.pr_url,
                merge_commit: payload.merge_commit,
              },
            ],
          }));
          break;
        }
        case "deploy.completed":
        case "deploy.rolled_back": {
          // 手動部署與回復沒有 AI 任務（task_id 為 null），不屬於任何工單
          if (!event.task_id) break;
          const payload = event.payload;
          const entry: DeployEventRef =
            "failed_deployment_id" in payload
              ? {
                  kind: "rolled_back",
                  key: payload.deployment_id,
                  fromVersion: payload.from_version,
                  toVersion: payload.to_version,
                  result: payload.result,
                  reason: payload.reason,
                }
              : { kind: "completed", key: payload.deployment_id, version: payload.version, services: payload.services };
          updateView(conversationOfTask(event.task_id), (view) => ({
            ...view,
            deploys: [...(view.deploys ?? []).filter((d) => d.key !== entry.key), entry],
          }));
          break;
        }
        case "qa.started": {
          const payload = event.payload;
          updateView(conversationOfTask(payload.task_id ?? ""), (view) => ({
            ...view,
            qa: {
              qa_run_id: payload.qa_run_id,
              application_id: payload.application_id,
              version: payload.version,
              status: "running",
              completed: 0,
              total: 0,
            },
          }));
          break;
        }
        case "qa.case.completed": {
          const payload = event.payload;
          // 批次事件沒有 task_id：用 qa.started 記下的 qa_run_id 對應，沒有的話找測試階段正在執行的那張工單
          const conversationId =
            Object.keys(views).find((id) => views[id]!.qa?.qa_run_id === payload.qa_run_id) ??
            Object.keys(views).find((id) => views[id]!.task.children.some((c) => c.stage === "testing" && c.status === "running"));
          updateView(conversationId, (view) => ({
            ...view,
            qa: {
              application_id: null,
              version: null,
              ...view.qa,
              qa_run_id: payload.qa_run_id,
              status: "running",
              completed: payload.completed,
              total: payload.total,
            },
          }));
          break;
        }
        case "qa.completed": {
          const payload = event.payload;
          const conversationId =
            Object.keys(views).find((id) => views[id]!.qa?.qa_run_id === payload.qa_run_id) ??
            Object.keys(views).find((id) => views[id]!.task.children.some((c) => c.stage === "testing" && c.status === "running"));
          updateView(conversationId, (view) => ({
            ...view,
            qa: {
              qa_run_id: payload.qa_run_id,
              application_id: payload.application_id,
              version: payload.version,
              status: payload.status,
              completed: payload.summary.total,
              total: payload.summary.total,
              summary: payload.summary,
              error_code: payload.error_code,
            },
          }));
          break;
        }
        case "document.created": {
          const doc = event.payload.specification;
          const conversationId = doc.conversation_id;
          if (!conversationId) break;
          setDocuments((current) => ({
            ...current,
            [conversationId]: upsertDocument(current[conversationId] ?? [], doc),
          }));
          break;
        }
      }
    },
    [clientOptions, setTask, reloadDocuments],
  );

  const handleEventRef = useRef(handleEvent);
  useEffect(() => {
    handleEventRef.current = handleEvent;
  }, [handleEvent]);
  const ready = state.phase === "ready";
  useEffect(() => {
    if (!ready) return;
    return subscribeProjectEvents(projectId, (event) => handleEventRef.current(event), clientOptions);
  }, [ready, projectId, clientOptions]);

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
  const deliver = async (
    conversationId: string,
    localId: string,
    content: string,
    attachments: Attachment[],
    replyTo?: string,
  ): Promise<boolean> => {
    const attachmentIds = attachments.map((a) => a.id);
    // 這段對話已有進行中的任務：當成補充訊息；否則送出需求交給 Agent
    // 合約已確認、等待程式碼生成的任務不算進行中（#52）：新的需求照常送出，後端會取消那個舊任務
    const current = taskViewsRef.current[conversationId]?.task;
    const busy = !!current && ACTIVE_TASK.has(current.status) && !isContractConfirmed(current) && !isAwaitingMerge(current);
    const result = busy
      ? await sendMessage(
          conversationId,
          { content, attachment_ids: attachmentIds, ...(replyTo ? { reply_to_task_id: replyTo } : {}) },
          clientOptions,
        )
      : await (async () => {
          const generated = await generate(
            {
              project_id: projectId,
              conversation_id: conversationId,
              request: content || ATTACHMENT_ONLY_REQUEST,
              attachment_ids: attachmentIds,
            },
            clientOptions,
          );
          if (!generated.ok) return generated;
          setTask(conversationId, generated.data.task);
          return { ...generated, data: generated.data.message };
        })();
    if (!result.ok) {
      const error = describeFailure(result);
      updateThread(conversationId, (t) => ({
        ...t,
        messages: t.messages.map((m) =>
          m.state !== "sent" && m.localId === localId ? { ...m, state: "failed", error } : m,
        ),
      }));
      if (replyTo) replyTargets.current.set(localId, replyTo);
      return false;
    }
    replyTargets.current.delete(localId);
    updateThread(conversationId, (t) => ({
      ...t,
      messages: t.messages
        // SSE 的 message.created 可能比回應先到：同一則訊息只留一份
        .filter((m) => !(m.state === "sent" && m.id === result.data.id))
        .map((m) => (m.state !== "sent" && m.localId === localId ? { ...sent(result.data), localId } : m)),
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
    return true;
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

  /** 合約修改意見：樂觀更新中欄訊息，走 sendMessage 並指定回覆的父任務（P4-d）。 */
  const sendRevision = (conversationId: string, taskId: string, content: string): Promise<boolean> => {
    localSeq += 1;
    const localId = `local-${localSeq}`;
    updateThread(conversationId, (t) => ({
      ...t,
      messages: [...t.messages, { state: "sending", localId, content, attachments: [], created_at: new Date().toISOString() }],
    }));
    return deliver(conversationId, localId, content, [], taskId);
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
    void deliver(selectedId, localId, message.content, message.attachments, replyTargets.current.get(localId));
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

  // ---- 任務控制：取消、重新執行、人工接管（#29） ----
  const runTaskAction = async (kind: TaskActionKind, conversationId: string, taskId: string) => {
    setPendingAction(kind);
    setActionNotice(null);
    const call = kind === "cancel" ? cancelTask : kind === "retry" ? retryTask : handoverTask;
    const result = await call(taskId, clientOptions);
    setPendingAction(null);
    if (!result.ok) {
      setActionNotice(describeFailure(result));
      return;
    }
    setTaskViews((current) => {
      const view = current[conversationId];
      return view ? { ...current, [conversationId]: { ...view, task: result.data } } : current;
    });
  };

  const taskActions = (context: ProgressContext): TaskActions | undefined => {
    const task = context.task?.task;
    const conversationId = context.conversation?.id;
    if (!task || !conversationId || !actor) return undefined;
    const canHandover = actor.permissions.includes("ai.tasks.manage");
    return {
      canControl: canHandover || task.created_by === actor.id,
      canHandover,
      onCancel: () => void runTaskAction("cancel", conversationId, task.id),
      onRetry: () => void runTaskAction("retry", conversationId, task.id),
      onHandover: () => void runTaskAction("handover", conversationId, task.id),
      pending: pendingAction,
      notice: actionNotice,
    };
  };

  // ---- 文件確認（#28）：同類型原本已確認的版本改成 superseded ----
  const markConfirmed = (spec: SpecificationItem) => {
    setDocuments((current) => {
      const next = Object.fromEntries(Object.entries(current).map(([id, list]) => [id, applyConfirmed(list, spec)]));
      // 清單裡還沒有這份（SSE 沒推過它）也要記下來，閘門的已確認份數才會到齊（#162）
      const id = spec.conversation_id;
      if (id && !next[id]?.some((d) => d.id === spec.id)) next[id] = upsertDocument(next[id] ?? [], spec);
      return next;
    });
    // 合約確認後後端把 architecture 轉 succeeded、父任務轉 queued：重抓任務讓工單更新（SSE 也會推）
    const taskId = spec.document_type === "service_contract" ? taskViewsRef.current[spec.conversation_id ?? ""]?.task.id : null;
    if (taskId && spec.conversation_id) {
      const conversationId = spec.conversation_id;
      void getTask(taskId, clientOptions).then((result) => {
        if (!result.ok) return;
        setTaskViews((current) => {
          const view = current[conversationId];
          return view ? { ...current, [conversationId]: { ...view, task: result.data } } : current;
        });
      });
    }
  };

  /** 開始生成成功：用回傳的任務（已回到 queued）更新右欄。 */
  const markContinued = (conversationId: string, task: AgentTask) => setTask(conversationId, task);

  const reviseHandler = (context: ProgressContext) => {
    const task = context.task?.task;
    const conversationId = context.conversation?.id;
    const archived = context.project.status === "archived";
    if (!task || !conversationId || archived || !(context.project.my_role !== null || context.project.can_write)) {
      return undefined;
    }
    // 只有任務正在等這份合約確認時，修改意見才會讓 Agent 產新版；其他時候不顯示輸入框
    if (!waitingContract(task)) return undefined;
    return (text: string) => sendRevision(conversationId, task.id, text);
  };

  const defaultProgress = (context: ProgressContext) => {
    const archived = context.project.status === "archived";
    return (
      <>
        <TaskProgress
          view={context.task}
          documents={context.documents}
          clientOptions={clientOptions}
          projectId={context.project.id}
          actions={taskActions(context)}
          canConfirm={!archived && context.project.can_write}
          canConfirmContract={
            !archived &&
            (context.project.my_role === "owner" ||
              (context.project.can_write && (actor?.permissions.includes("contracts.confirm") ?? false)))
          }
          canContinue={
            !!context.task &&
            (context.project.my_role === "owner" || (!!actor && context.task.task.created_by === actor.id))
          }
          onConfirmed={markConfirmed}
          onContinued={(task) => {
            if (context.conversation) markContinued(context.conversation.id, task);
          }}
          onRevise={reviseHandler(context)}
        />
        <ProjectSummary
          projectId={context.project.id}
          canRefresh={!archived && (context.project.my_role !== null || context.project.can_write)}
          reloadKey={summaryKey}
          clientOptions={clientOptions}
        />
      </>
    );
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
              {selectedId && taskViews[selectedId]?.task.status === "waiting_user" && canWrite ? (
                <p className="ws-waiting-hint" data-testid="waiting-hint">
                  {isAwaitingDocuments(taskViews[selectedId]!.task)
                    ? "需求文件等你確認；要修改需求，直接在下方說明，AI 會產生新版文件。"
                    : waitingContract(taskViews[selectedId]!.task)
                      ? "服務合約等你確認；要修改就直接在下方輸入修改意見。"
                      : "AI 正在等你回覆上面的問題，直接在下方輸入回覆即可，任務會接著完成。"}
                </p>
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

        <ProgressPanel conversation={selected}>
          {(renderProgress ?? defaultProgress)({
            project,
            conversation: selected,
            task: selectedId ? (taskViews[selectedId] ?? null) : null,
            documents: selectedId ? (documents[selectedId] ?? []) : [],
          })}
        </ProgressPanel>
      </div>
    </>
  );
}
