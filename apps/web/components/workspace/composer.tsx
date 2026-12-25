"use client";

import type { Attachment } from "@jb-one/shared-types";
import { useRef, useState, type DragEvent, type FormEvent, type KeyboardEvent } from "react";

import { Button } from "@/components/ui/button";
import { describeFailure } from "@/lib/projects-api";
import { uploadAttachment, type WorkspaceClientOptions } from "@/lib/conversations-api";
import { PendingAttachmentIcon } from "./attachment-chip";
import { ACCEPT_ATTRIBUTE, checkFile, formatBytes } from "./workspace-format";

type Upload =
  | { key: string; file: File; status: "uploading"; progress: number }
  | { key: string; file: File; status: "done"; attachment: Attachment }
  | { key: string; file: File; status: "failed"; error: string };

let uploadSeq = 0;

/**
 * 中欄下方的輸入框：Enter 送出、Shift+Enter 換行；拖放或選檔上傳附件（顯示進度，失敗可重試）。
 * 附件先上傳拿到 id，送出訊息時一起帶上。
 */
export function Composer({
  projectId,
  conversationId,
  disabled,
  disabledReason,
  clientOptions,
  onSend,
}: {
  projectId: string;
  conversationId: string;
  disabled: boolean;
  disabledReason?: string;
  clientOptions?: WorkspaceClientOptions;
  onSend: (content: string, attachments: Attachment[]) => void;
}) {
  const [text, setText] = useState("");
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const patch = (key: string, next: Upload) =>
    setUploads((current) => current.map((item) => (item.key === key ? next : item)));

  const startUpload = async (key: string, file: File) => {
    patch(key, { key, file, status: "uploading", progress: 0 });
    const result = await uploadAttachment(
      projectId,
      file,
      {
        conversationId,
        onProgress: (progress) =>
          setUploads((current) =>
            current.map((item) =>
              item.key === key && item.status === "uploading" ? { ...item, progress } : item,
            ),
          ),
      },
      clientOptions,
    );
    if (result.ok) patch(key, { key, file, status: "done", attachment: result.data });
    else patch(key, { key, file, status: "failed", error: describeFailure(result) });
  };

  const addFiles = (files: Iterable<File>) => {
    const added: Upload[] = [];
    for (const file of files) {
      uploadSeq += 1;
      const key = `upload-${uploadSeq}`;
      const problem = checkFile(file);
      added.push(
        problem
          ? { key, file, status: "failed", error: problem }
          : { key, file, status: "uploading", progress: 0 },
      );
    }
    setUploads((current) => [...current, ...added]);
    for (const item of added) {
      if (item.status === "uploading") void startUpload(item.key, item.file);
    }
  };

  const uploading = uploads.some((item) => item.status === "uploading");
  const ready = uploads.flatMap((item) => (item.status === "done" ? [item.attachment] : []));
  const canSend = !disabled && !uploading && (text.trim().length > 0 || ready.length > 0);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (!canSend) return;
    onSend(text.trim(), ready);
    setText("");
    setUploads((current) => current.filter((item) => item.status !== "done"));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    if (disabled) return;
    addFiles(Array.from(event.dataTransfer.files));
  };

  return (
    <form
      className="composer"
      aria-label="輸入訊息"
      data-dragging={dragging ? "true" : undefined}
      onSubmit={submit}
      onDragOver={(event) => {
        event.preventDefault();
        if (!disabled) setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={onDrop}
    >
      {uploads.length > 0 ? (
        <ul className="upload-list" aria-label="附件">
          {uploads.map((item) => (
            <li key={item.key} className="att" data-status={item.status}>
              <div className="att-row">
                <PendingAttachmentIcon />
                <span className="att-name">{item.file.name}</span>
                <span className="data ml-auto shrink-0 text-ink-3">{formatBytes(item.file.size)}</span>
                {item.status === "failed" && checkFile(item.file) === null ? (
                  <Button variant="text" className="text-xs" onClick={() => void startUpload(item.key, item.file)}>
                    重試
                  </Button>
                ) : null}
                <Button
                  variant="text"
                  className="text-xs"
                  aria-label={`移除 ${item.file.name}`}
                  onClick={() => setUploads((current) => current.filter((u) => u.key !== item.key))}
                >
                  移除
                </Button>
              </div>
              {item.status === "uploading" ? (
                <div
                  className="upload-bar"
                  role="progressbar"
                  aria-label={`${item.file.name} 上傳進度`}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={item.progress}
                >
                  <span style={{ width: `${item.progress}%` }} />
                </div>
              ) : null}
              {item.status === "failed" ? (
                <p role="alert" className="text-xs text-bad">
                  上傳失敗：{item.error}
                </p>
              ) : null}
              {item.status === "done" ? <p className="text-xs text-ok">已上傳，送出訊息時一起附上。</p> : null}
            </li>
          ))}
        </ul>
      ) : null}

      <label htmlFor="composer-input" className="sr-only">
        訊息內容
      </label>
      <textarea
        id="composer-input"
        value={text}
        disabled={disabled}
        maxLength={20000}
        placeholder={disabled ? disabledReason : "描述你的需求，或補充、修改前面說過的內容。可以把檔案拖進來。"}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
      />
      <div className="tools">
        <input
          ref={fileInput}
          type="file"
          multiple
          hidden
          accept={ACCEPT_ATTRIBUTE}
          aria-label="選擇附件"
          data-testid="composer-file-input"
          onChange={(event) => {
            if (event.target.files) addFiles(Array.from(event.target.files));
            event.target.value = "";
          }}
        />
        <Button variant="text" className="text-xs" disabled={disabled} onClick={() => fileInput.current?.click()}>
          附加檔案
        </Button>
        <span className="spacer" />
        <span className="text-xs text-ink-3 max-tablet:hidden">Enter 送出 · Shift+Enter 換行</span>
        <Button type="submit" className="px-3 py-1 text-xs" disabled={!canSend}>
          送出
        </Button>
      </div>
    </form>
  );
}
