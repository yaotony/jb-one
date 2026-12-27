"use client";

import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Label } from "@/components/ui/field";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { describeFailure } from "@/lib/projects-api";
import { getRollbackPreview, rollbackProduction } from "@/lib/releases-api";

import { SchemaCheckView, ServiceChanges } from "./release-format";

/**
 * 正式環境手動回復（頁內面板）：先顯示 dry-run（資料結構、服務差異），
 * 被擋下（`blocked`）就不能確認；原因必填，確認後 POST 回復並顯示「已排入」。
 */
export function ProductionRollbackDialog({
  applicationId,
  versionId,
  versionNumber,
  onClose,
  onQueued,
}: {
  applicationId: string;
  versionId: string;
  versionNumber: number;
  onClose: () => void;
  /** 回復已排入（202）後呼叫，讓列表重新載入。 */
  onQueued?: () => void;
}) {
  const preview = useLoader(() => getRollbackPreview(applicationId, versionId), [applicationId, versionId]);
  const [reason, setReason] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [queued, setQueued] = React.useState(false);
  const reasonId = React.useId();
  const state = preview.state;
  const blocked = state.status === "ready" && state.data.blocked;
  const reasonText = reason.trim();

  async function confirm() {
    setError(null);
    setBusy(true);
    const result = await rollbackProduction(applicationId, { to_version_id: versionId, reason: reasonText });
    setBusy(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    setQueued(true);
    onQueued?.();
  }

  return (
    <Copy paper="pink" role="dialog" aria-label={`回復正式環境到 v${versionNumber}`} className="mt-4 space-y-3 p-4">
      <div className="flex items-center justify-between gap-3">
        <h3>
          回復正式環境到 <span className="data">v{versionNumber}</span>
        </h3>
        <Button variant="text" onClick={onClose}>
          關閉
        </Button>
      </div>

      {queued ? (
        <p role="status" className="rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          已排入回復，正式環境會切回 v{versionNumber}。可在上方部署紀錄查看進度。
        </p>
      ) : null}

      {state.status === "loading" ? <LoadingState label="正在預覽回復…" /> : null}
      {state.status === "error" ? <ErrorState title="無法取得回復預覽">{describeFailure(state.result)}</ErrorState> : null}

      {state.status === "ready" ? (
        <>
          <p className="data">
            v{state.data.from_version.version} → v{state.data.to_version.version}
          </p>
          {state.data.blocked ? (
            <p role="alert" className="rounded-[var(--radius)] bg-bad-bg px-3 py-2 text-bad">
              不能回復到這個版本：資料結構與目前的資料不相容。
            </p>
          ) : null}
          <section aria-label="資料結構">
            <h4 className="mb-1">資料結構預覽（dry-run）</h4>
            <SchemaCheckView check={state.data.schema_check} />
          </section>
          <section aria-label="服務變更">
            <h4 className="mb-1">服務變更</h4>
            <ServiceChanges services={state.data.services} />
          </section>
          <div>
            <Label htmlFor={reasonId}>回復原因（必填）</Label>
            <textarea
              id={reasonId}
              className="field-input min-h-20"
              value={reason}
              disabled={queued}
              onChange={(event) => setReason(event.target.value)}
            />
          </div>
          {error ? <ErrorState title="無法回復">{error}</ErrorState> : null}
          <div className="flex items-center gap-2">
            <Button
              variant="danger"
              disabled={blocked || reasonText === "" || busy || queued}
              onClick={() => void confirm()}
            >
              {busy ? "送出中…" : "確認回復"}
            </Button>
            <Button variant="secondary" onClick={onClose}>
              取消
            </Button>
            {reasonText === "" && !blocked && !queued ? <span className="text-ink-3">請先填寫回復原因</span> : null}
          </div>
        </>
      ) : null}
    </Copy>
  );
}
