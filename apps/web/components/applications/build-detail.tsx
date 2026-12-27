"use client";

import type { Build, BuildDiff, BuildLog, SecurityFinding } from "@jb-one/shared-types";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/field";
import { Table, Td, Th, Tr } from "@/components/admin/table";
import { Pill } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { commentPullRequest, getBuild, getBuildDiff, getBuildLog, retryBuild } from "@/lib/code-services-api";
import { describeFailure, type AuthedClientOptions } from "@/lib/projects-api";
import { listBuildFindings } from "@/lib/security-api";
import { cn } from "@/lib/utils";
import {
  BuildStatusPill,
  CheckStatusPill,
  formatDuration,
  isBuildInProgress,
  shortCommit,
  TRIGGER_LABEL,
} from "./build-status";
import { DiffViewer } from "./diff-viewer";
import { SeverityPill, TOOL_LABEL } from "./security-format";

/** 安全掃描的三項檢查代碼；有任何一項就顯示 findings 表。 */
const SECURITY_CHECKS: ReadonlySet<string> = new Set(["semgrep", "trivy_image", "gitleaks"]);

/** 進行中的建置每 3 秒重新讀一次。 */
export const BUILD_POLL_INTERVAL_MS = 3000;

type SubTab = "checks" | "log" | "diff";

const SUB_TABS: readonly { id: SubTab; label: string }[] = [
  { id: "checks", label: "檢查結果" },
  { id: "log", label: "日誌" },
  { id: "diff", label: "程式碼差異" },
];

type Loadable<T> =
  | { phase: "loading" }
  | { phase: "ready"; data: T }
  | { phase: "error"; message: string };

/** 建置詳情（換建置時由父層用 key 重新掛載）：狀態、檢查結果、日誌、程式碼差異；進行中時輪詢，失敗且有權限時可重試。 */
export function BuildDetail({
  buildId,
  clientOptions,
  onBuildUpdate,
  onRetried,
}: {
  buildId: string;
  clientOptions?: AuthedClientOptions;
  /** 讀到新的建置狀態時通知列表同步。 */
  onBuildUpdate?: (build: Build) => void;
  /** 重試成功後，切到新的建置。 */
  onRetried?: (build: Build) => void;
}) {
  const [build, setBuild] = useState<Loadable<Build>>({ phase: "loading" });
  const [tab, setTab] = useState<SubTab>("checks");
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const onUpdateRef = useRef(onBuildUpdate);
  useEffect(() => {
    onUpdateRef.current = onBuildUpdate;
  });

  const current = build.phase === "ready" ? build.data : null;
  const status = current?.status;
  const inProgress = status !== undefined && isBuildInProgress(status);

  useEffect(() => {
    let cancelled = false;
    void getBuild(buildId, clientOptions).then((result) => {
      if (cancelled) return;
      if (!result.ok) {
        setBuild({ phase: "error", message: describeFailure(result) });
        return;
      }
      setBuild({ phase: "ready", data: result.data });
      onUpdateRef.current?.(result.data);
    });
    return () => {
      cancelled = true;
    };
  }, [buildId, clientOptions]);

  // 進行中就輪詢，直到結束；unmount 或換建置時清掉計時器
  useEffect(() => {
    if (!inProgress) return;
    let cancelled = false;
    const timer = setInterval(() => {
      void getBuild(buildId, clientOptions).then((result) => {
        if (cancelled || !result.ok) return;
        setBuild({ phase: "ready", data: result.data });
        onUpdateRef.current?.(result.data);
      });
    }, BUILD_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [buildId, inProgress, clientOptions]);

  const retry = async () => {
    setRetrying(true);
    setRetryError(null);
    const result = await retryBuild(buildId, clientOptions);
    setRetrying(false);
    if (!result.ok) {
      setRetryError(describeFailure(result));
      return;
    }
    onRetried?.(result.data);
  };

  if (build.phase === "loading") return <LoadingState label="正在載入建置…" />;
  if (build.phase === "error") return <ErrorState title="無法載入建置">{build.message}</ErrorState>;

  const data = build.data;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <BuildStatusPill status={data.status} />
          <span className="data">{data.git_branch}@{shortCommit(data.git_commit)}</span>
          <span className="text-ink-3">{TRIGGER_LABEL[data.trigger]}・第 {data.attempt} 次</span>
        </div>
        {data.can_manage && data.status === "failed" ? (
          <Button onClick={() => void retry()} disabled={retrying}>
            重試
          </Button>
        ) : null}
      </div>

      {retryError ? <ErrorState title="重試失敗">{retryError}</ErrorState> : null}

      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
        <dt className="text-ink-3">映像 digest</dt>
        <dd className="data break-all">{data.image_digest ?? "—"}</dd>
        <dt className="text-ink-3">耗時</dt>
        <dd className="data">{formatDuration(data.duration_ms)}</dd>
        {data.error_message ? (
          <>
            <dt className="text-ink-3">錯誤訊息</dt>
            <dd className="text-bad">{data.error_message}</dd>
          </>
        ) : null}
      </dl>

      <div role="tablist" aria-label="建置詳情" className="flex gap-1 border-b border-dashed border-rule">
        {SUB_TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            onClick={() => setTab(item.id)}
            className={cn(
              "-mb-px border-b-2 px-3 py-1.5 text-ink-2 hover:text-ink",
              tab === item.id ? "border-ink font-bold text-ink" : "border-transparent",
            )}
          >
            {item.label}
          </button>
        ))}
      </div>

      {data.pr_number !== null && data.task_id !== null && data.can_manage ? (
        <PullRequestComment
          key={`${data.service_id}:${data.pr_number}`}
          serviceId={data.service_id}
          prNumber={data.pr_number}
          clientOptions={clientOptions}
        />
      ) : null}

      {tab === "checks" ? <ChecksPanel build={data} /> : null}
      {tab === "checks" && data.checks.some((check) => SECURITY_CHECKS.has(check.name)) ? (
        <FindingsPanel buildId={buildId} status={data.status} clientOptions={clientOptions} />
      ) : null}
      {tab === "log" ? <LogPanel buildId={buildId} status={data.status} clientOptions={clientOptions} /> : null}
      {tab === "diff" ? <DiffPanel buildId={buildId} clientOptions={clientOptions} /> : null}
    </div>
  );
}

function ChecksPanel({ build }: { build: Build }) {
  if (build.checks.length === 0) {
    return <p className="text-ink-3">還沒有檢查結果。</p>;
  }
  return (
    <ul aria-label="檢查結果" className="m-0 list-none space-y-2 p-0">
      {build.checks.map((check) => (
        <li key={check.name} className="border-t border-dashed border-rule pt-2 first:border-t-0 first:pt-0">
          <div className="flex flex-wrap items-center gap-3">
            <span className="font-medium">{check.label}</span>
            <CheckStatusPill status={check.status} />
            <span className="text-ink-2">{check.summary}</span>
            <span className="data ml-auto text-xs text-ink-3">{formatDuration(check.duration_ms)}</span>
          </div>
          {check.details.length > 0 ? (
            <pre className="data mt-2 overflow-x-auto whitespace-pre-wrap rounded-[var(--radius)] bg-copy4 p-2 text-xs">
              {check.details.join("\n")}
            </pre>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

function FindingsPanel({
  buildId,
  status,
  clientOptions,
}: {
  buildId: string;
  status: string;
  clientOptions?: AuthedClientOptions;
}) {
  const state = useLoad<SecurityFinding[]>(async () => {
    const result = await listBuildFindings(buildId, clientOptions);
    return result.ok ? { ok: true, data: result.data } : { ok: false, message: describeFailure(result) };
  }, `${buildId}:${status}`);

  return (
    <section aria-label="安全掃描發現" className="space-y-2">
      <h3>安全掃描發現</h3>
      {state.phase === "loading" ? <LoadingState label="正在載入掃描發現…" /> : null}
      {state.phase === "error" ? <ErrorState title="無法載入掃描發現">{state.message}</ErrorState> : null}
      {state.phase === "ready" && state.data.length === 0 ? (
        <p className="text-ink-3">這次建置沒有掃描發現。</p>
      ) : null}
      {state.phase === "ready" && state.data.length > 0 ? (
        <Table aria-label="掃描發現">
          <thead>
            <tr>
              <Th>嚴重度</Th>
              <Th>工具</Th>
              <Th>規則</Th>
              <Th>位置</Th>
              <Th>套件</Th>
              <Th>例外</Th>
            </tr>
          </thead>
          <tbody>
            {state.data.map((finding) => (
              <Tr key={finding.id}>
                <Td>
                  <SeverityPill severity={finding.severity} />
                </Td>
                <Td>{TOOL_LABEL[finding.tool]}</Td>
                <Td>
                  <span className="data">{finding.rule_id}</span>
                  <span className="block text-xs text-ink-3">{finding.message}</span>
                </Td>
                <Td className="data">
                  {finding.file ? `${finding.file}${finding.line !== null ? `:${finding.line}` : ""}` : "—"}
                </Td>
                <Td className="data">
                  {finding.package
                    ? `${finding.package} ${finding.installed_version ?? "?"}${
                        finding.fixed_version ? ` → ${finding.fixed_version}` : "（尚無修正版）"
                      }`
                    : "—"}
                </Td>
                <Td>{finding.exception_id !== null ? <Pill tone="gray">已例外</Pill> : "—"}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
      ) : null}
    </section>
  );
}

/** 載入一次資料；`reloadKey` 變了（例如建置狀態改變）就重新讀。 */
function useLoad<T>(
  load: () => Promise<{ ok: true; data: T } | { ok: false; message: string }>,
  reloadKey: string,
): Loadable<T> {
  const [state, setState] = useState<Loadable<T>>({ phase: "loading" });
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });
  useEffect(() => {
    let cancelled = false;
    void loadRef.current().then((result) => {
      if (cancelled) return;
      setState(result.ok ? { phase: "ready", data: result.data } : { phase: "error", message: result.message });
    });
    return () => {
      cancelled = true;
    };
  }, [reloadKey]);
  return state;
}

function LogPanel({
  buildId,
  status,
  clientOptions,
}: {
  buildId: string;
  status: string;
  clientOptions?: AuthedClientOptions;
}) {
  const state = useLoad<BuildLog>(async () => {
    const result = await getBuildLog(buildId, clientOptions);
    return result.ok ? { ok: true, data: result.data } : { ok: false, message: describeFailure(result) };
  }, `${buildId}:${status}`);

  if (state.phase === "loading") return <LoadingState label="正在載入日誌…" />;
  if (state.phase === "error") return <ErrorState title="無法載入日誌">{state.message}</ErrorState>;
  const log = state.data;
  if (!log.available) return <p className="text-ink-3">還沒有日誌</p>;
  return (
    <div className="space-y-2">
      {log.truncated ? <p className="text-xs text-ink-3">只顯示最後一段</p> : null}
      <pre
        aria-label="建置日誌"
        className="data max-h-[480px] overflow-auto whitespace-pre-wrap rounded-[var(--radius)] bg-copy4 p-3 text-xs"
      >
        {log.content}
      </pre>
    </div>
  );
}

function DiffPanel({ buildId, clientOptions }: { buildId: string; clientOptions?: AuthedClientOptions }) {
  const state = useLoad<BuildDiff>(async () => {
    const result = await getBuildDiff(buildId, clientOptions);
    return result.ok ? { ok: true, data: result.data } : { ok: false, message: describeFailure(result) };
  }, buildId);

  if (state.phase === "loading") return <LoadingState label="正在載入程式碼差異…" />;
  if (state.phase === "error") return <ErrorState title="無法載入程式碼差異">{state.message}</ErrorState>;
  return <DiffViewer diff={state.data} />;
}

const COMMENT_MAX_LENGTH = 4000;

/**
 * 對 AI 開的 PR 留意見（#53）：意見交給程式碼階段的 Agent 重跑；
 * 只有能管理這個應用的人（`can_manage`）看得到，其他人整塊不顯示。
 */
function PullRequestComment({
  serviceId,
  prNumber,
  clientOptions,
}: {
  serviceId: string;
  prNumber: number;
  clientOptions?: AuthedClientOptions;
}) {
  const [body, setBody] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [handedOver, setHandedOver] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const text = body.trim();
    if (!text) {
      setError("請輸入意見內容。");
      return;
    }
    setSubmitting(true);
    setError(null);
    setHandedOver(false);
    const result = await commentPullRequest(serviceId, prNumber, text, clientOptions);
    setSubmitting(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    setBody("");
    setHandedOver(true);
  };

  return (
    <form aria-label="PR 留意見" className="space-y-2" onSubmit={(e) => void submit(e)} noValidate>
      <Label htmlFor={`pr-comment-${prNumber}`}>對 PR #{prNumber} 留意見</Label>
      <textarea
        id={`pr-comment-${prNumber}`}
        className="field-input min-h-[72px] w-full"
        value={body}
        maxLength={COMMENT_MAX_LENGTH}
        onChange={(e) => setBody(e.target.value)}
        placeholder="例如：匯出的 Excel 請加上部門小計"
      />
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" disabled={submitting}>
          {submitting ? "送出中…" : "送出意見"}
        </Button>
        <span className="text-xs text-ink-3">Agent 會依意見產生新 commit，重跑建置與檢查。</span>
      </div>
      {error ? <ErrorState title="無法送出意見">{error}</ErrorState> : null}
      {handedOver ? (
        <p role="status" className="text-ok">
          已交給 Agent 重跑
        </p>
      ) : null}
    </form>
  );
}
