"use client";

import type { ReleaseDetail } from "@jb-one/shared-types";
import Link from "next/link";
import * as React from "react";

import { useLoader } from "@/components/admin/use-loader";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Label } from "@/components/ui/field";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { createRelease, getReleasePreview } from "@/lib/releases-api";
import { describeFailure } from "@/lib/projects-api";

import {
  ChangeClassPill,
  GateList,
  SchemaCheckView,
  ServiceChanges,
  STAGE_LABEL,
  versionArrow,
} from "./release-format";

const NOTE_MAX = 2000;

/** 409 的 `error.details` 若是一串帶 message 的項目（未通過的閘門、被擋下的欄位），逐項列出。 */
function detailMessages(details: unknown[]): string[] {
  return details.flatMap((item) => {
    if (typeof item !== "object" || item === null) return [];
    const message = (item as { message?: unknown }).message;
    return typeof message === "string" && message ? [message] : [];
  });
}

/** 送出後的說明：Project owner 申請 dsl_only 會自動通過並直接部署。 */
function createdMessage(release: ReleaseDetail): string {
  if (release.status === "deployed") return "已送出發布申請，owner 階段自動通過，已部署到正式環境。";
  if (release.status === "failed") return `已送出發布申請，但發布失敗：${release.error_message ?? release.error_code ?? "請查看申請"}`;
  if (release.status === "owner_approved") return "已送出發布申請，owner 階段已通過，等待 IT Admin 核准。";
  if (release.status === "pending") return "已送出發布申請，等待 Project owner 核准。";
  return "已送出發布申請。";
}

/**
 * 申請發布對話框（頁內面板，不用瀏覽器對話框）：開啟時取得預覽
 * （變更類型、需要誰核准、閘門、資料結構、服務變更），`can_request` 為 true 才能送出。
 */
export function ReleaseRequestDialog({
  applicationId,
  versionId,
  onClose,
  onRequested,
}: {
  applicationId: string;
  /** 要發布的版本（目前的測試版本）。 */
  versionId: string;
  onClose: () => void;
  onRequested?: (release: ReleaseDetail) => void;
}) {
  const preview = useLoader(() => getReleasePreview(applicationId, versionId), [applicationId, versionId]);
  const [note, setNote] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<{ message: string; details: string[] } | null>(null);
  const [created, setCreated] = React.useState<ReleaseDetail | null>(null);
  const noteId = React.useId();
  const state = preview.state;

  async function submit() {
    setError(null);
    setBusy(true);
    const trimmed = note.trim();
    const result = await createRelease(applicationId, trimmed ? { version_id: versionId, note: trimmed } : { version_id: versionId });
    setBusy(false);
    if (!result.ok) {
      setError({
        message: describeFailure(result),
        details: result.kind === "http" ? detailMessages(result.error.details) : [],
      });
      return;
    }
    setCreated(result.data);
    onRequested?.(result.data);
  }

  return (
    <Copy paper="blue" role="dialog" aria-label="申請發布" className="mt-4 space-y-3 p-4">
      <div className="flex items-center justify-between gap-3">
        <h3>申請發布到正式環境</h3>
        <Button variant="text" onClick={onClose}>
          關閉
        </Button>
      </div>

      {created ? (
        <div role="status" className="space-y-2 rounded-[var(--radius)] bg-ok-bg px-3 py-2 text-ok">
          <p>{createdMessage(created)}</p>
          <Link href={`/applications/releases/${created.id}`} className="underline">
            查看申請
          </Link>
        </div>
      ) : null}

      {state.status === "loading" ? <LoadingState label="正在檢查發布條件…" /> : null}
      {state.status === "error" ? <ErrorState title="無法取得發布預覽">{describeFailure(state.result)}</ErrorState> : null}

      {state.status === "ready" ? (
        <>
          <dl className="grid grid-cols-[auto_1fr] items-baseline gap-x-6 gap-y-2">
            <dt className="text-ink-3">發布版本</dt>
            <dd className="data font-bold">{versionArrow(state.data.base_version, state.data.version)}</dd>
            <dt className="text-ink-3">變更類型</dt>
            <dd>
              <ChangeClassPill value={state.data.change_class} />
            </dd>
            <dt className="text-ink-3">需要核准</dt>
            <dd>
              {state.data.required_stages.length === 0
                ? "不需要核准"
                : state.data.required_stages.map((stage) => STAGE_LABEL[stage] ?? stage).join(" → ")}
              {state.data.owner_auto_approved ? (
                <p className="text-ink-3">你是 Project owner，owner 階段會自動通過。</p>
              ) : null}
            </dd>
          </dl>

          {state.data.in_progress_release_id ? (
            <p role="note" className="rounded-[var(--radius)] bg-warn-bg px-3 py-2">
              這個應用已有進行中的發布申請，處理完才能再申請。{" "}
              <Link href={`/applications/releases/${state.data.in_progress_release_id}`} className="underline">
                查看進行中的申請
              </Link>
            </p>
          ) : null}

          <section aria-label="閘門檢查">
            <h4 className="mb-1">閘門檢查</h4>
            <GateList gates={state.data.gates} />
          </section>

          <section aria-label="資料結構">
            <h4 className="mb-1">資料結構預覽</h4>
            <SchemaCheckView check={state.data.schema_check} />
            {state.data.schema_blocked ? (
              <p role="alert" className="mt-1 text-bad">
                資料結構變更會被擋下，請依建議修改後再申請。
              </p>
            ) : null}
          </section>

          <section aria-label="服務變更">
            <h4 className="mb-1">服務變更</h4>
            <ServiceChanges services={state.data.services} />
          </section>

          <div>
            <Label htmlFor={noteId}>說明（選填）</Label>
            <textarea
              id={noteId}
              className="field-input min-h-20"
              value={note}
              maxLength={NOTE_MAX}
              disabled={created !== null}
              onChange={(event) => setNote(event.target.value)}
            />
            <p className="text-right text-[12px] text-ink-3">
              {note.length}／{NOTE_MAX}
            </p>
          </div>

          {error ? (
            <ErrorState title="無法送出申請">
              <p>{error.message}</p>
              {error.details.length > 0 ? (
                <ul className="mt-1 list-disc pl-5">
                  {error.details.map((message, index) => (
                    <li key={index}>{message}</li>
                  ))}
                </ul>
              ) : null}
            </ErrorState>
          ) : null}

          <div className="flex items-center gap-2">
            <Button disabled={!state.data.can_request || busy || created !== null} onClick={() => void submit()}>
              {busy ? "送出中…" : "送出申請"}
            </Button>
            <Button variant="secondary" onClick={onClose}>
              取消
            </Button>
            {!state.data.can_request && created === null ? (
              <span className="text-ink-3">尚有條件未通過，不能送出。</span>
            ) : null}
          </div>
        </>
      ) : null}
    </Copy>
  );
}
