"use client";

import type { AgentTask, SpecificationItem } from "@jb-one/shared-types";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Pill } from "@/components/ui/pill";
import type { ApiClientOptions } from "@/lib/api-client";
import { describeFailure } from "@/lib/projects-api";
import { confirmSpecification, continueTask } from "@/lib/tasks-api";
import { SPEC_STATUS } from "./document-preview";

/** 閘門時父任務 `result.documents` 的一筆（任務對應的六份需求文件）。 */
interface GateDocument {
  id: string;
  document_type: string;
  version: number;
}

/** 閘門要確認的文件與它們在右欄文件清單裡的最新狀態。 */
export function gateDocuments(task: AgentTask, documents: SpecificationItem[]) {
  const raw = task.result?.documents;
  const refs: GateDocument[] = Array.isArray(raw)
    ? raw.filter((d): d is GateDocument => typeof d === "object" && d !== null && typeof (d as GateDocument).id === "string")
    : [];
  return refs.map((ref) => {
    const spec = documents.find((d) => d.id === ref.id) ?? null;
    return { ref, spec, confirmed: spec?.status === "confirmed" };
  });
}

/**
 * 「需求文件待確認」區塊（#86）：需求分析做完後任務停在確認文件閘門。
 * 顯示這一版六份文件的確認進度；六份都確認、且是專案 Owner 或任務發起人才能按「開始生成應用」，
 * 不能按時用文字說明原因（不只靠 tooltip）。要修改需求就在對話說明，AI 會產生新版文件。
 */
export function GenerationGate({
  task,
  documents,
  clientOptions,
  canConfirm = false,
  canContinue = false,
  onConfirmed,
  onContinued,
  onOpen,
}: {
  task: AgentTask;
  documents: SpecificationItem[];
  clientOptions?: ApiClientOptions;
  /** 專案 Owner 或管理者：可以確認文件（#28） */
  canConfirm?: boolean;
  /** 專案 Owner 或任務發起人：可以開始生成 */
  canContinue?: boolean;
  onConfirmed?: (spec: SpecificationItem) => void;
  /** 開始生成成功：用回傳的任務更新畫面 */
  onContinued?: (task: AgentTask) => void;
  onOpen?: (doc: SpecificationItem) => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const items = gateDocuments(task, documents);
  const total = items.length;
  const confirmedCount = items.filter((i) => i.confirmed).length;
  const allConfirmed = total > 0 && confirmedCount === total;
  const version = typeof task.result?.documents_version === "number" ? task.result.documents_version : null;

  const reasons: string[] = [];
  if (!allConfirmed) reasons.push(`請先確認 ${total || 6} 份需求文件（已確認 ${confirmedCount}/${total || 6}）`);
  if (!canContinue) reasons.push("只有專案 Owner 或任務發起人可以開始生成");
  const canStart = reasons.length === 0;

  const confirmAll = async () => {
    setConfirming(true);
    setError(null);
    for (const item of items) {
      if (item.confirmed) continue;
      const result = await confirmSpecification(item.ref.id, clientOptions);
      if (!result.ok) {
        setError(describeFailure(result));
        break;
      }
      onConfirmed?.(result.data);
    }
    setConfirming(false);
  };

  const start = async () => {
    setStarting(true);
    setError(null);
    const result = await continueTask(task.id, clientOptions);
    setStarting(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    onContinued?.(result.data);
  };

  return (
    <section role="status" className="waiting-notice generation-gate" data-testid="generation-gate" aria-labelledby="gate-title">
      <h3 id="gate-title" className="task-subhead">
        需求文件待確認
      </h3>
      <p className="text-xs text-ink-2" data-testid="gate-progress">
        {version !== null ? `需求文件 v${version}：` : "需求文件："}已確認 {confirmedCount}/{total || 6}
      </p>
      {items.length ? (
        <ul className="gate-docs" aria-label="待確認的需求文件">
          {items.map(({ ref, spec, confirmed }) => (
            <li key={ref.id}>
              {spec && onOpen ? (
                <button type="button" className="gate-doc-name" onClick={() => onOpen(spec)}>
                  {spec.filename}
                </button>
              ) : (
                <span className="gate-doc-name">{spec?.filename ?? ref.document_type}</span>
              )}
              <Pill tone={confirmed ? SPEC_STATUS.confirmed.tone : SPEC_STATUS.draft.tone}>
                {confirmed ? "已確認" : "待確認"}
              </Pill>
            </li>
          ))}
        </ul>
      ) : null}
      <p className="text-xs text-ink-2">要修改需求，直接在對話說明，AI 會產生新版文件。</p>
      {error ? (
        <p role="alert" className="task-error">
          {error}
        </p>
      ) : null}
      <div className="gate-actions">
        {canConfirm && !allConfirmed ? (
          <Button variant="secondary" onClick={() => void confirmAll()} disabled={confirming || starting}>
            {confirming ? "確認中…" : "確認這一版文件"}
          </Button>
        ) : null}
        <Button
          onClick={() => void start()}
          disabled={!canStart || starting || confirming}
          aria-describedby={reasons.length ? "gate-reasons" : undefined}
        >
          {starting ? "開始中…" : "開始生成應用"}
        </Button>
      </div>
      {reasons.length ? (
        <ul id="gate-reasons" className="gate-reasons text-xs text-ink-2" data-testid="gate-reasons">
          {reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
