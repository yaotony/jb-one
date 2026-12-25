"use client";

import type { Specification, SpecificationItem } from "@jb-one/shared-types";
import { X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { Button } from "@/components/ui/button";
import { ErrorState, LoadingState } from "@/components/ui/state";
import type { ApiClientOptions } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { getSpecification } from "@/lib/tasks-api";

type State = { phase: "loading" } | { phase: "ready"; spec: Specification } | { phase: "error"; message: string };

/** 產出文件預覽：Markdown 渲染（GFM 表格）；結構化 JSON 以等寬字顯示。Esc 或關閉鈕關閉。 */
export function DocumentPreview({
  document,
  onClose,
  clientOptions,
}: {
  document: SpecificationItem;
  onClose: () => void;
  clientOptions?: ApiClientOptions;
}) {
  const [state, setState] = useState<State>({ phase: "loading" });
  const closeButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const result = await getSpecification(document.id, clientOptions);
      if (cancelled) return;
      setState(result.ok ? { phase: "ready", spec: result.data } : { phase: "error", message: describeFailure(result) });
    })();
    return () => {
      cancelled = true;
    };
  }, [document.id, clientOptions]);

  useEffect(() => {
    closeButton.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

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
          <h2 id="doc-preview-title">{document.filename}</h2>
          <span className="ws-tag">v{document.version}・{document.status === "draft" ? "草稿" : "已確認"}</span>
          <Button ref={closeButton} variant="text" onClick={onClose} aria-label="關閉預覽">
            <X aria-hidden className="size-4" />
          </Button>
        </div>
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
