"use client";

import type { Application, QaRun, QaRunDetail } from "@jb-one/shared-types";
import * as React from "react";

import { Table, Td, Th, Tr } from "@/components/admin/table";
import { useLoader } from "@/components/admin/use-loader";
import { formatDateTime } from "@/components/admin/users-admin";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { cancelQaRun, createQaRun, getQaRun, getQaRunLog, listApplicationQaRuns } from "@/lib/qa-api";

import { DASH } from "./application-status";
import { Pager } from "./pager";
import {
  QA_TRIGGER_LABEL,
  QA_TYPE_LABEL,
  QaResultPill,
  QaRunStatusPill,
  QaTypeSummary,
  isQaActive,
  typeBreakdown,
} from "./qa-format";

const PAGE_SIZE = 20;

async function loadRuns(
  id: string,
  page: number,
): Promise<ApiResult<{ items: QaRun[]; total: number; canRun: boolean | null }>> {
  const result = await listApplicationQaRuns(id, { page, pageSize: PAGE_SIZE });
  if (!result.ok) return result;
  const canRun = typeof result.meta.can_run === "boolean" ? result.meta.can_run : null;
  return {
    ...result,
    data: { items: result.data, total: Number(result.meta.total ?? result.data.length), canRun },
  };
}

/** 觸發、取消 QA 失敗時的人話訊息。 */
export function qaActionError(result: Extract<ApiResult<unknown>, { ok: false }>): string {
  if (result.kind === "http") {
    if (result.error.code === "QA_RUN_IN_PROGRESS") {
      return "這個應用已經有進行中的 QA 執行，請等它結束，或先取消進行中的執行後再重新執行。";
    }
    if (result.error.code === "APP_NOT_DEPLOYED") {
      return "這個版本還沒有部署到測試環境，請先到「版本」分頁部署後再執行 QA。";
    }
    if (result.status === 403) return "你沒有權限執行或取消這個應用的 QA。";
    if (result.status === 409) return "這次執行已經結束，不能再取消。";
  }
  return describeFailure(result);
}

/**
 * 測試分頁（P5-b1 #75）：QA 執行列表與單次執行明細。
 * 「重新執行 QA」：依列表回應的 `meta.can_run`（Project 成員或 `applications.manage`）顯示；
 * 舊的回應沒有這個欄位時，退回看列表的 `can_run` 或應用的 `can_manage`（後端最後仍會檢查，403 時顯示錯誤）。執行中每隔 `pollIntervalMs` 自動重新載入。
 */
export function ApplicationTests({
  application,
  initialRunId = null,
  pollIntervalMs = 2000,
}: {
  application: Application;
  /** `?tab=tests&run=`：開啟時直接顯示的執行明細。 */
  initialRunId?: string | null;
  pollIntervalMs?: number;
}) {
  const applicationId = application.id;
  const [page, setPage] = React.useState(1);
  const [runId, setRunId] = React.useState<string | null>(initialRunId);
  const [starting, setStarting] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const runs = useLoader(() => loadRuns(applicationId, page), [applicationId, page]);
  const state = runs.state;
  const reload = runs.reload;
  const items = state.status === "ready" ? state.data.items : [];
  const hasActive = items.some((item) => isQaActive(item.status));
  React.useEffect(() => {
    if (!hasActive) return;
    const timer = setTimeout(reload, pollIntervalMs);
    return () => clearTimeout(timer);
  }, [hasActive, pollIntervalMs, reload, state]);

  const metaCanRun = state.status === "ready" ? state.data.canRun : null;
  const canRun =
    metaCanRun ?? (items.length > 0 ? items.some((item) => item.can_run) : application.can_manage);
  const noTestVersion = !application.test_version_id;

  async function start() {
    setStarting(true);
    setError(null);
    const result = await createQaRun(applicationId, {});
    setStarting(false);
    if (!result.ok) {
      setError(qaActionError(result));
      return;
    }
    setPage(1);
    setRunId(result.data.id);
    reload();
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <h2>QA 自動測試</h2>
        <div className="flex flex-wrap items-center gap-2">
          {noTestVersion ? <span className="text-ink-3">先部署一個版本到測試環境才能執行 QA</span> : null}
          {canRun ? (
            <Button variant="secondary" disabled={starting || noTestVersion} onClick={() => void start()}>
              {starting ? "排入中…" : "重新執行 QA"}
            </Button>
          ) : null}
        </div>
      </div>
      {error ? (
        <ErrorState title="無法執行 QA" className="mb-3">
          {error}
        </ErrorState>
      ) : null}

      {runId ? (
        <QaRunView
          key={runId}
          runId={runId}
          pollIntervalMs={pollIntervalMs}
          onBack={() => setRunId(null)}
          onChanged={reload}
          onError={setError}
        />
      ) : (
        <RunList state={state} page={page} onPage={setPage} onOpen={setRunId} />
      )}
    </div>
  );
}

function RunList({
  state,
  page,
  onPage,
  onOpen,
}: {
  state: ReturnType<typeof useLoader<{ items: QaRun[]; total: number }>>["state"];
  page: number;
  onPage: (page: number) => void;
  onOpen: (id: string) => void;
}) {
  if (state.status === "loading") return <LoadingState label="正在載入 QA 執行…" />;
  if (state.status === "error") return <ErrorState title="無法載入 QA 執行">{describeFailure(state.result)}</ErrorState>;
  const { items, total } = state.data;
  if (items.length === 0) {
    return <EmptyState title="還沒有 QA 執行">AI 生成流程部署到測試環境後會自動執行 QA；也可以按「重新執行 QA」手動執行。</EmptyState>;
  }
  return (
    <div>
      <Table aria-label="QA 執行列表">
        <thead>
          <tr>
            <Th numeric>版本</Th>
            <Th>狀態</Th>
            <Th>各類型通過數</Th>
            <Th>觸發方式</Th>
            <Th>開始</Th>
            <Th>完成</Th>
            <Th className="text-right">操作</Th>
          </tr>
        </thead>
        <tbody>
          {items.map((run) => (
            <Tr key={run.id}>
              <Td numeric>v{run.version}</Td>
              <Td>
                <QaRunStatusPill status={run.status} />
              </Td>
              <Td>
                <QaTypeSummary summary={run.summary} />
              </Td>
              <Td>{QA_TRIGGER_LABEL[run.triggered_by] ?? run.triggered_by}</Td>
              <Td className="data whitespace-nowrap">{formatDateTime(run.started_at)}</Td>
              <Td className="data whitespace-nowrap">{formatDateTime(run.completed_at)}</Td>
              <Td className="text-right">
                <Button variant="text" aria-label={`查看 v${run.version} 的執行明細`} onClick={() => onOpen(run.id)}>
                  查看明細
                </Button>
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      <Pager page={page} pageSize={PAGE_SIZE} total={total} onPage={onPage} />
    </div>
  );
}

/** 單次執行明細：摘要、錯誤、案例結果（可展開日誌摘錄）、下載完整日誌、取消。 */
function QaRunView({
  runId,
  pollIntervalMs,
  onBack,
  onChanged,
  onError,
}: {
  runId: string;
  pollIntervalMs: number;
  onBack: () => void;
  onChanged: () => void;
  onError: (message: string | null) => void;
}) {
  const detail = useLoader(() => getQaRun(runId), [runId]);
  const state = detail.state;
  const reload = detail.reload;
  const [expanded, setExpanded] = React.useState<Set<string>>(new Set());
  const [notice, setNotice] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState<"cancel" | "download" | null>(null);
  const active = state.status === "ready" && isQaActive(state.data.status);
  React.useEffect(() => {
    if (!active) return;
    const timer = setTimeout(() => {
      reload();
      onChanged();
    }, pollIntervalMs);
    return () => clearTimeout(timer);
  }, [active, pollIntervalMs, reload, onChanged, state]);

  function toggle(id: string) {
    setExpanded((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  async function cancel() {
    setBusy("cancel");
    onError(null);
    const result = await cancelQaRun(runId);
    setBusy(null);
    if (!result.ok) {
      onError(qaActionError(result));
      return;
    }
    reload();
    onChanged();
  }

  async function download() {
    setBusy("download");
    setNotice(null);
    const result = await getQaRunLog(runId);
    setBusy(null);
    if (!result.ok) {
      setNotice(`無法下載日誌：${describeFailure(result)}`);
      return;
    }
    if (!result.data.available) {
      setNotice("這次執行沒有可下載的日誌。");
      return;
    }
    const url = URL.createObjectURL(new Blob([result.data.content], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `qa-run-${runId}.log`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    setNotice(result.data.truncated ? "日誌太長，下載的檔案只包含結尾部分。" : "已下載日誌。");
  }

  const back = (
    <Button variant="text" onClick={onBack} className="mb-2">
      ← 回到執行列表
    </Button>
  );
  if (state.status === "loading") {
    return (
      <>
        {back}
        <LoadingState label="正在載入執行明細…" />
      </>
    );
  }
  if (state.status === "error") {
    const notFound = state.result.kind === "http" && state.result.status === 404;
    return (
      <>
        {back}
        <ErrorState title={notFound ? "找不到這次 QA 執行，或你沒有權限查看" : "無法載入執行明細"}>
          {notFound ? null : describeFailure(state.result)}
        </ErrorState>
      </>
    );
  }
  const run: QaRunDetail = state.data;
  const { summary } = run;
  return (
    <section aria-label="QA 執行明細">
      {back}
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <h3>
          <span className="data">v{run.version}</span> 的 QA 執行
        </h3>
        <QaRunStatusPill status={run.status} />
        <span className="text-ink-3">
          {QA_TRIGGER_LABEL[run.triggered_by] ?? run.triggered_by}
          {run.requested_by ? `・${run.requested_by.username}` : ""}
        </span>
        <span className="data text-ink-3">
          {formatDateTime(run.started_at)} → {formatDateTime(run.completed_at)}
        </span>
        <div className="ml-auto flex gap-2">
          {run.can_cancel ? (
            <Button variant="danger" disabled={busy === "cancel"} onClick={() => void cancel()}>
              取消執行
            </Button>
          ) : null}
          <Button variant="secondary" disabled={busy === "download"} onClick={() => void download()}>
            下載完整日誌
          </Button>
        </div>
      </div>
      {notice ? (
        <p role="status" className="mb-2 text-ink-2">
          {notice}
        </p>
      ) : null}

      <dl aria-label="執行摘要" className="mb-3 flex flex-wrap gap-x-6 gap-y-1">
        <Figure label="總數" value={summary.total} />
        <Figure label="通過" value={summary.passed} />
        <Figure label="失敗" value={summary.failed} bad />
        <Figure label="錯誤" value={summary.error} bad />
        <Figure label="略過" value={summary.skipped} />
        {typeBreakdown(summary).map(({ type, label, counts }) => (
          <Figure key={type} label={label} value={`${counts.passed}/${counts.total}`} />
        ))}
      </dl>

      {run.error_code || run.error_message ? (
        <ErrorState title={run.status === "error" ? "QA 環境無法使用" : "QA 執行發生錯誤"} className="mb-3">
          {run.error_message ?? "沒有更多說明。"}
          {run.error_code ? <span className="data ml-2 text-ink-3">{run.error_code}</span> : null}
        </ErrorState>
      ) : null}

      {run.results.length === 0 ? (
        <EmptyState title={isQaActive(run.status) ? "測試進行中，結果會陸續出現" : "這次執行沒有案例結果"} />
      ) : (
        <Table aria-label="案例結果">
          <thead>
            <tr>
              <Th>類型</Th>
              <Th>案例</Th>
              <Th>結果</Th>
              <Th numeric>耗時</Th>
              <Th>訊息</Th>
              <Th className="text-right">日誌</Th>
            </tr>
          </thead>
          <tbody>
            {run.results.map((result) => {
              const open = expanded.has(result.id);
              return (
                <React.Fragment key={result.id}>
                  <Tr>
                    <Td>{QA_TYPE_LABEL[result.test_case.type] ?? result.test_case.type}</Td>
                    <Td>{result.test_case.title}</Td>
                    <Td>
                      <QaResultPill status={result.status} />
                    </Td>
                    <Td numeric>{result.duration_ms === null ? DASH : `${result.duration_ms} ms`}</Td>
                    <Td>{result.message ?? <span className="text-ink-3">{DASH}</span>}</Td>
                    <Td className="text-right">
                      {result.log_excerpt ? (
                        <Button
                          variant="text"
                          aria-expanded={open}
                          aria-label={`${open ? "收合" : "展開"}日誌：${result.test_case.title}`}
                          onClick={() => toggle(result.id)}
                        >
                          {open ? "收合日誌" : "展開日誌"}
                        </Button>
                      ) : (
                        <span className="text-ink-3">{DASH}</span>
                      )}
                    </Td>
                  </Tr>
                  {open && result.log_excerpt ? (
                    <tr>
                      <td colSpan={6} className="bg-copy4 px-3 py-2">
                        <pre
                          aria-label={`日誌摘錄：${result.test_case.title}`}
                          tabIndex={0}
                          className="data max-h-64 overflow-auto whitespace-pre-wrap"
                        >
                          {result.log_excerpt}
                        </pre>
                      </td>
                    </tr>
                  ) : null}
                </React.Fragment>
              );
            })}
          </tbody>
        </Table>
      )}
    </section>
  );
}

function Figure({ label, value, bad = false }: { label: string; value: number | string; bad?: boolean }) {
  const failing = bad && typeof value === "number" && value > 0;
  return (
    <div className="flex items-baseline gap-1.5">
      <dt className="text-ink-2">{label}</dt>
      <dd className={failing ? "data font-bold text-stamp" : "data font-bold"}>{value}</dd>
    </div>
  );
}
