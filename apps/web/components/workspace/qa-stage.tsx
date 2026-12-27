"use client";

import type { AgentTask, QaRunStatus, QaSummary, QaTaskResult } from "@jb-one/shared-types";
import Link from "next/link";

import { QA_TYPE_LABEL, QaRunStatusPill, typeBreakdown } from "@/components/applications/qa-format";

/** SSE（`qa.*`）帶來的即時 QA 狀態；重新整理後沒有就用 testing 子任務的 `result`。 */
export interface QaLiveRef {
  qa_run_id: string;
  application_id: string | null;
  version: number | null;
  status: QaRunStatus;
  /** `qa.case.completed` 的進度 */
  completed: number;
  total: number;
  /** `qa.completed` 才有 */
  summary?: QaSummary;
  error_code?: string | null;
}

/** 新任務樹上會實際執行的 testing 階段（舊任務樹是 `implemented=false`／`not_implemented` 的佔位）。 */
export function testingStage(task: AgentTask): AgentTask | undefined {
  return task.children.find((c) => c.stage === "testing" && c.implemented && c.status !== "not_implemented");
}

/** 只接受平台自己的 QA 明細連結（`/applications/<id>?tab=tests&run=<id>`），其他一律不連結。 */
const QA_LINK = /^\/applications\/[^/?#\s]+\?tab=tests&run=[^&#\s]+$/;

export function safeQaLink(link: unknown): string | null {
  return typeof link === "string" && QA_LINK.test(link) ? link : null;
}

function isSummary(value: unknown): value is QaSummary {
  return typeof value === "object" && value !== null && typeof (value as QaSummary).total === "number";
}

/** 子任務的 QA 結果（只取畫面用得到的欄位；舊資料或執行中沒有就是 null）。 */
function fromResult(child: AgentTask): Partial<QaTaskResult> | null {
  return child.result && typeof child.result === "object" ? (child.result as Partial<QaTaskResult>) : null;
}

/**
 * 工作區「測試」階段卡（P5-b1 #75）：總結狀態、各類型通過／失敗數、執行中的進度，以及「查看 QA 執行」連結。
 * 沒有任何資料（階段還在排隊）就不顯示。
 */
export function QaStageCard({ task, live }: { task: AgentTask; live?: QaLiveRef }) {
  const child = testingStage(task);
  if (!child) return null;
  const result = fromResult(child);
  const summary = live?.summary ?? (isSummary(result?.qa_summary) ? result.qa_summary : null);
  const resultStatus = result?.qa_status;
  const status: QaRunStatus | null = live?.status ?? resultStatus ?? (child.status === "running" ? "running" : null);
  if (!status && !summary) return null;
  const href =
    safeQaLink(result?.qa_url) ??
    (live?.application_id
      ? safeQaLink(`/applications/${live.application_id}?tab=tests&run=${live.qa_run_id}`)
      : null);
  const rows = summary ? typeBreakdown(summary) : [];
  const running = status === "running" || status === "queued";
  return (
    <section aria-labelledby="qa-stage-title" data-testid="qa-stage" data-status={status ?? undefined}>
      <h3 id="qa-stage-title" className="task-subhead">
        QA 測試
      </h3>
      <div className="flex items-center gap-2">
        {status ? <QaRunStatusPill status={status} /> : null}
        {summary ? (
          <span className="data text-xs text-ink-2">
            通過 {summary.passed}／{summary.total}
            {summary.failed + summary.error > 0 ? `・失敗 ${summary.failed + summary.error}` : ""}
          </span>
        ) : null}
      </div>
      {running && live && live.total > 0 ? (
        <p className="mt-1 flex items-center gap-2 text-xs text-ink-2">
          <progress
            aria-label="QA 進度"
            value={live.completed}
            max={live.total}
            className="h-1.5 w-32"
          />
          <span className="data" data-testid="qa-progress">
            已完成 {live.completed}/{live.total} 個案例
          </span>
        </p>
      ) : null}
      {rows.length ? (
        <ul className="mt-1 space-y-0.5" aria-label="各類型測試結果">
          {rows.map(({ type, counts }) => (
            <li key={type} className="data text-xs" data-testid={`qa-type-${type}`}>
              <span className="font-medium">{QA_TYPE_LABEL[type]}</span>　通過 {counts.passed}　失敗{" "}
              <span className={counts.failed + counts.error > 0 ? "font-bold text-stamp" : undefined}>
                {counts.failed + counts.error}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {href ? (
        <p className="mt-1 text-xs">
          <Link href={href} className="text-ink-2 underline">
            查看 QA 執行
          </Link>
        </p>
      ) : null}
    </section>
  );
}
