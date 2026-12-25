"use client";

import type { Specification, SpecificationItem, SpecificationStatus } from "@jb-one/shared-types";
import { X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { Button } from "@/components/ui/button";
import { Pill, type PillTone } from "@/components/ui/pill";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { confirmSpecification, getSpecification, listSpecifications } from "@/lib/tasks-api";

type State = { phase: "loading" } | { phase: "ready"; spec: Specification } | { phase: "error"; message: string };

export const SPEC_STATUS: Record<SpecificationStatus, { label: string; tone: PillTone }> = {
  draft: { label: "草稿", tone: "gray" },
  confirmed: { label: "已確認", tone: "ok" },
  superseded: { label: "已被取代", tone: "gray" },
};

/** 確認一份文件後，同類型原本已確認的版本改成 superseded（與後端規則一致）。 */
export function applyConfirmed(list: SpecificationItem[], confirmed: SpecificationItem): SpecificationItem[] {
  return list.map((item) => {
    if (item.id === confirmed.id) return { ...item, ...confirmed };
    if (item.document_type === confirmed.document_type && item.status === "confirmed") {
      return { ...item, status: "superseded" };
    }
    return item;
  });
}

/**
 * 產出文件預覽：Markdown 渲染（GFM 表格）；結構化 JSON 以等寬字顯示。Esc 或關閉鈕關閉。
 *
 * #28：同一段對話同類型的舊版本可以用下拉切換；`canConfirm`（專案 Owner 或管理者）才有
 * 「確認此版」按鈕，確認後同類型原本已確認的版本改成「已被取代」。
 */
export function DocumentPreview({
  document,
  onClose,
  clientOptions,
  canConfirm = false,
  onConfirmed,
}: {
  document: SpecificationItem;
  onClose: () => void;
  clientOptions?: ApiClientOptions;
  canConfirm?: boolean;
  onConfirmed?: (spec: SpecificationItem) => void;
}) {
  const [current, setCurrent] = useState<SpecificationItem>(document);
  const [versions, setVersions] = useState<SpecificationItem[]>([document]);
  const [state, setState] = useState<State>({ phase: "loading" });
  const [confirming, setConfirming] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const closeButton = useRef<HTMLButtonElement>(null);

  // 同對話同類型的全部版本（新到舊）
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const result = await listSpecifications(document.project_id, document.conversation_id, clientOptions, {
        type: document.document_type,
        latest: false,
      });
      if (cancelled || !result.ok) return;
      const list = [...result.data].sort((a, b) => b.version - a.version);
      setVersions(list.some((v) => v.id === document.id) ? list : [document, ...list]);
    })();
    return () => {
      cancelled = true;
    };
  }, [document, clientOptions]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const result = await getSpecification(current.id, clientOptions);
      if (cancelled) return;
      setState(result.ok ? { phase: "ready", spec: result.data } : { phase: "error", message: describeFailure(result) });
    })();
    return () => {
      cancelled = true;
    };
  }, [current.id, clientOptions]);

  useEffect(() => {
    closeButton.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const switchTo = (id: string) => {
    const next = versions.find((v) => v.id === id);
    if (!next || next.id === current.id) return;
    setConfirmError(null);
    setState({ phase: "loading" });
    setCurrent(next);
  };

  const confirm = async () => {
    setConfirming(true);
    setConfirmError(null);
    const result = await confirmSpecification(current.id, clientOptions);
    setConfirming(false);
    if (!result.ok) {
      setConfirmError(describeFailure(result));
      return;
    }
    const item: SpecificationItem = result.data;
    setCurrent(item);
    setVersions((list) => applyConfirmed(list, item));
    onConfirmed?.(item);
  };

  const status = SPEC_STATUS[current.status];

  return (
    <div className="doc-preview-backdrop" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="doc-preview-title"
        className="doc-preview"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="doc-preview-head">
          <h2 id="doc-preview-title">{current.filename}</h2>
          {versions.length > 1 ? (
            <select
              className="field-input doc-version"
              aria-label="切換版本"
              value={current.id}
              onChange={(event) => switchTo(event.target.value)}
            >
              {versions.map((v) => (
                <option key={v.id} value={v.id}>
                  v{v.version}
                  {v.status === "confirmed" ? "（已確認）" : ""}
                </option>
              ))}
            </select>
          ) : (
            <span className="ws-tag">v{current.version}</span>
          )}
          <Pill tone={status.tone} data-testid="doc-status">
            {status.label}
          </Pill>
          {canConfirm && current.status !== "confirmed" ? (
            <Button variant="secondary" onClick={() => void confirm()} disabled={confirming}>
              {confirming ? "確認中…" : "確認此版"}
            </Button>
          ) : null}
          <Button ref={closeButton} variant="text" onClick={onClose} aria-label="關閉預覽">
            <X aria-hidden className="size-4" />
          </Button>
        </div>
        {confirmError ? (
          <p role="alert" className="task-error mx-4 mt-3">
            {confirmError}
          </p>
        ) : null}
        <div className="doc-preview-body">
          {state.phase === "loading" ? <LoadingState label="正在載入文件…" /> : null}
          {state.phase === "error" ? <ErrorState title="無法載入文件">{state.message}</ErrorState> : null}
          {state.phase === "ready" ? (
            state.spec.content !== null ? (
              <div className="md" data-testid="markdown-preview">
                <Markdown remarkPlugins={[remarkGfm]}>{state.spec.content}</Markdown>
              </div>
            ) : (
              <pre className="data doc-json">{JSON.stringify(state.spec.structured, null, 2)}</pre>
            )
          ) : null}
        </div>
      </div>
    </div>
  );
}
