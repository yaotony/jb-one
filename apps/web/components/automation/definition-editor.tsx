"use client";

import * as React from "react";

import { Label } from "@/components/ui/field";
import type { ApiResult } from "@/lib/api-client";
import { describeFailure } from "@/lib/admin-api";

type Failure = Extract<ApiResult<unknown>, { ok: false }>;

/** 先在前端解析 JSON；失敗時回錯誤訊息（不送出）。 */
export function parseDefinition(text: string): { ok: true; value: unknown } | { ok: false; error: string } {
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch (error) {
    return { ok: false, error: `JSON 格式錯誤：${error instanceof Error ? error.message : String(error)}` };
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** 定義送出後的錯誤：節點不在白名單逐一列出；格式錯誤列出後端 details。 */
export function DefinitionErrors({ parseError, failure }: { parseError?: string | null; failure?: Failure | null }) {
  if (parseError) {
    return (
      <div role="alert" className="mt-2 rounded-[var(--radius)] border border-stamp/60 bg-bad-bg p-3">
        <p className="font-bold text-bad">{parseError}</p>
      </div>
    );
  }
  if (!failure) return null;
  const details = failure.kind === "http" ? failure.error.details : [];
  const code = failure.kind === "http" ? failure.error.code : null;
  let lines: string[] = [];
  if (code === "AUTOMATION_NODE_NOT_ALLOWED") {
    lines = details
      .filter(isRecord)
      .map((item) => `節點「${String(item.name)}」（${String(item.type)}）不在允許清單`);
  } else if (code === "AUTOMATION_DEFINITION_INVALID") {
    lines = details
      .filter(isRecord)
      .map((item) =>
        typeof item.index === "number" ? `第 ${item.index + 1} 個節點：${String(item.problem)}` : String(item.problem),
      );
  }
  return (
    <div role="alert" className="mt-2 rounded-[var(--radius)] border border-stamp/60 bg-bad-bg p-3">
      <p className="font-bold text-bad">{describeFailure(failure)}</p>
      {lines.length > 0 ? (
        <ul className="mt-1 list-disc pl-5">
          {lines.map((line, index) => (
            <li key={`${index}-${line}`}>{line}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** 流程定義（n8n workflow JSON）的文字編輯區。 */
export function DefinitionEditor({
  id,
  value,
  onChange,
  label = "流程定義（n8n workflow JSON）",
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  label?: string;
}) {
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <textarea
        id={id}
        rows={14}
        spellCheck={false}
        className="field-input data w-full"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <p className="mt-1 text-[12.5px] text-ink-3">
        可從 n8n 編輯器複製整個 workflow 貼上。需要剛好一個觸發節點（Webhook 或平台事件觸發），只能用允許清單內的節點；
        驗章 secret 請寫 <code className="data">__JB_ONE_WEBHOOK_SECRET__</code>，啟用時平台才注入。
      </p>
    </div>
  );
}
