"use client";

import type { ProjectContext } from "@jb-one/shared-types";
import { useEffect, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { Button } from "@/components/ui/button";
import type { ApiClientOptions } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { getProjectContext, refreshProjectContext } from "@/lib/tasks-api";
import { formatTokens } from "./task-format";
import { formatTime } from "./workspace-format";

type State =
  | { phase: "loading" }
  | { phase: "ready"; context: ProjectContext }
  | { phase: "error"; message: string };

/**
 * 右欄「AI 記得的專案摘要」（#28）：可展開；成員可以按「重新整理摘要」要求 AI 重寫。
 * `reloadKey` 改變時重新載入（任務完成後摘要會由 Agent 更新）。
 */
export function ProjectSummary({
  projectId,
  canRefresh,
  reloadKey = 0,
  clientOptions,
}: {
  projectId: string;
  canRefresh: boolean;
  reloadKey?: number;
  clientOptions?: ApiClientOptions;
}) {
  const [state, setState] = useState<State>({ phase: "loading" });
  const [refreshing, setRefreshing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const result = await getProjectContext(projectId, clientOptions);
      if (cancelled) return;
      setState(result.ok ? { phase: "ready", context: result.data } : { phase: "error", message: describeFailure(result) });
    })();
    return () => {
      cancelled = true;
    };
  }, [projectId, reloadKey, clientOptions]);

  const refresh = async () => {
    setRefreshing(true);
    setNotice(null);
    const result = await refreshProjectContext(projectId, clientOptions);
    setRefreshing(false);
    if (!result.ok) {
      setNotice(describeFailure(result));
      return;
    }
    setState({ phase: "ready", context: result.data });
  };

  const context = state.phase === "ready" ? state.context : null;

  return (
    <section className="project-summary" aria-labelledby="project-summary-title" data-testid="project-summary">
      <details>
        <summary>
          <span id="project-summary-title" className="task-subhead">
            AI 記得的專案摘要
          </span>
          {context?.updated_at ? <span className="ml-2 text-xs text-ink-3">更新於 {formatTime(context.updated_at)}</span> : null}
        </summary>
        <div className="project-summary-body">
          {state.phase === "loading" ? <p className="text-xs text-ink-3">正在載入摘要…</p> : null}
          {state.phase === "error" ? <p className="text-xs text-ink-3">{state.message}</p> : null}
          {context ? (
            context.summary ? (
              <>
                <div className="md" data-testid="project-summary-text">
                  <Markdown remarkPlugins={[remarkGfm]}>{context.summary}</Markdown>
                </div>
                <p className="data text-xs text-ink-3">
                  約 {formatTokens(context.token_estimate)} tokens（上限 {formatTokens(context.summary_max_tokens)}）
                </p>
              </>
            ) : (
              <p className="text-xs text-ink-3">還沒有摘要；需求分析完成後 AI 會自動整理。</p>
            )
          ) : null}
          {notice ? (
            <p role="alert" className="task-error">
              {notice}
            </p>
          ) : null}
          {canRefresh ? (
            <Button variant="secondary" className="mt-2" onClick={() => void refresh()} disabled={refreshing}>
              {refreshing ? "整理中…" : "重新整理摘要"}
            </Button>
          ) : null}
        </div>
      </details>
    </section>
  );
}
