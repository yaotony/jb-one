"use client";

import type { Application } from "@jb-one/shared-types";
import * as React from "react";

import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { ErrorState } from "@/components/ui/state";
import { resetTestData } from "@/lib/applications-api";
import { describeFailure } from "@/lib/projects-api";

/**
 * 重設測試資料：清空測試環境所有資料表的資料（結構保留）。高風險，頁內面板要求輸入應用代碼才能確認。
 */
export function TestDataReset({ application, onClose }: { application: Application; onClose: () => void }) {
  const [code, setCode] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [deleted, setDeleted] = React.useState<number | null>(null);
  const inputId = React.useId();

  async function confirm() {
    setBusy(true);
    setError(null);
    const result = await resetTestData(application.id, { confirm_code: code });
    setBusy(false);
    if (!result.ok) {
      setError(describeFailure(result));
      return;
    }
    setDeleted(result.data.rows_deleted_total);
  }

  return (
    <Copy paper="pink" role="group" aria-label="重設測試資料" className="mb-4 space-y-3 p-3">
      <h2>重設測試資料</h2>
      {deleted === null ? (
        <>
          <p>
            這會清空測試環境所有資料表的資料，無法復原；資料表結構會保留。請輸入應用代碼{" "}
            <span className="data font-bold">{application.code}</span> 確認。
          </p>
          <div>
            <Label htmlFor={inputId}>應用代碼</Label>
            <Input
              id={inputId}
              value={code}
              autoComplete="off"
              className="data max-w-[320px]"
              onChange={(event) => setCode(event.target.value)}
            />
          </div>
          {error ? <ErrorState title="重設失敗">{error}</ErrorState> : null}
          <div className="flex gap-2">
            <Button variant="danger" disabled={busy || code !== application.code} onClick={() => void confirm()}>
              {busy ? "重設中…" : "確認重設"}
            </Button>
            <Button variant="secondary" disabled={busy} onClick={onClose}>
              取消
            </Button>
          </div>
        </>
      ) : (
        <>
          <p role="status" className="text-ok">
            已清空 {deleted} 筆資料
          </p>
          <Button variant="secondary" onClick={onClose}>
            關閉
          </Button>
        </>
      )}
    </Copy>
  );
}
