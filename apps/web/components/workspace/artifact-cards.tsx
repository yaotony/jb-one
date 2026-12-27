"use client";

import type { AgentTask, GenerationArtifact } from "@jb-one/shared-types";
import { X } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";

/** 各 counts 欄位的中文名稱；沒列到的直接顯示欄位代碼。 */
const COUNT_LABEL: Record<string, string> = {
  modules: "模組",
  menu_items: "選單項目",
  roles: "角色",
  pages: "頁面",
  entities: "實體",
  fields: "欄位",
  permissions: "權限",
  list: "列表",
  form: "表單",
  detail: "明細",
  dashboard: "儀表板頁",
  dashboards: "儀表板",
  approvals: "簽核流程",
  states: "狀態",
  transitions: "轉換",
  version: "版本",
  flows: "條流程",
  nodes: "個節點",
  manual_inputs: "項需人工提供",
};

/** 只接受 `/apps/<code>/test`（測試環境入口）與 `/apps/<code>`（正式環境，舊訊息）；其他一律不連結。 */
const APP_LINK = /^\/apps\/[a-z][a-z0-9_]{1,39}(?:\/test)?$/;

export function safeAppLink(link: string | null | undefined): string | null {
  return link && APP_LINK.test(link) ? link : null;
}

function formatCount(key: string, value: number): string {
  return key === "version" ? `v${value}` : `${value} ${COUNT_LABEL[key] ?? key}`;
}

/** 依階段順序取出子任務 `result.artifact`。 */
export function taskArtifacts(task: AgentTask): { stage: string; artifact: GenerationArtifact }[] {
  return [...task.children]
    .sort((a, b) => a.order_index - b.order_index)
    .flatMap((child) => {
      const artifact = child.result?.artifact;
      if (!artifact || typeof artifact !== "object" || typeof (artifact as GenerationArtifact).title !== "string") return [];
      return [{ stage: child.stage ?? child.id, artifact: artifact as GenerationArtifact }];
    });
}

/**
 * 產出卡（#86）：每個 Metadata 階段做完就多一張，顯示標題、摘要與數量；
 * 「查看明細」用浮層列出 items；應用版本卡有「開啟測試環境」連結。
 */
export function ArtifactCards({ task }: { task: AgentTask }) {
  const [open, setOpen] = useState<GenerationArtifact | null>(null);
  const cards = taskArtifacts(task);
  if (!cards.length) return null;
  return (
    <section aria-labelledby="artifacts-title">
      <h3 id="artifacts-title" className="task-subhead">
        生成產出
      </h3>
      <ul className="artifact-cards" aria-label="生成產出卡">
        {cards.map(({ stage, artifact }) => {
          const link = safeAppLink(artifact.link);
          return (
            <li key={stage} className="artifact-card" data-testid={`artifact-${stage}`} data-kind={artifact.kind}>
              <h4 className="artifact-title">{artifact.title}</h4>
              {artifact.summary ? <p className="artifact-summary">{artifact.summary}</p> : null}
              <p className="artifact-counts data">
                {Object.entries(artifact.counts ?? {}).map(([key, value]) => (
                  <span key={key}>{formatCount(key, value)}</span>
                ))}
              </p>
              <div className="artifact-actions">
                {artifact.items?.length ? (
                  <Button variant="secondary" onClick={() => setOpen(artifact)} aria-label={`查看${artifact.title}明細`}>
                    查看明細
                  </Button>
                ) : null}
                {link ? (
                  <Link href={link} className="artifact-link">
                    開啟測試環境
                  </Link>
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>
      {open ? <ArtifactDialog artifact={open} onClose={() => setOpen(null)} /> : null}
    </section>
  );
}

function ArtifactDialog({ artifact, onClose }: { artifact: GenerationArtifact; onClose: () => void }) {
  const closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    closeButton.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const link = safeAppLink(artifact.link);

  return (
    <div className="doc-preview-backdrop" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="artifact-dialog-title"
        className="doc-preview"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="doc-preview-head">
          <h2 id="artifact-dialog-title">{artifact.title}</h2>
          <Button ref={closeButton} variant="text" onClick={onClose} aria-label="關閉明細">
            <X aria-hidden className="size-4" />
          </Button>
        </div>
        <div className="doc-preview-body">
          {artifact.summary ? <p className="artifact-summary">{artifact.summary}</p> : null}
          <ul className="artifact-items" aria-label={`${artifact.title}明細`}>
            {artifact.items.map((item, index) => (
              <li key={index}>
                <strong>{item.label}</strong>
                {item.detail ? <span className="text-ink-2">　{item.detail}</span> : null}
              </li>
            ))}
          </ul>
          {link ? (
            <p className="mt-3">
              <Link href={link} className="artifact-link">
                開啟測試環境
              </Link>
            </p>
          ) : null}
        </div>
      </div>
    </div>
  );
}
