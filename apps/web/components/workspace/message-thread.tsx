"use client";

import type { Attachment, Message } from "@jb-one/shared-types";
import Link from "next/link";
import { Fragment, useEffect, useRef, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import type { ApiClientOptions } from "@/lib/api-client";
import { AttachmentChip } from "./attachment-chip";
import { formatTime, messageFrom, speakerLabel } from "./workspace-format";

/** 畫面上的訊息：伺服器回來的，或還在送／送失敗的本機訊息（樂觀更新）。 */
export type ThreadMessage =
  // localId：樂觀更新成功後保留原本的 key，畫面不重新掛載
  | (Message & { state: "sent"; localId?: string })
  | {
      state: "sending" | "failed";
      localId: string;
      content: string;
      attachments: Attachment[];
      created_at: string;
      error?: string;
    };

/**
 * 訊息裡的 `/apps/<code>/test`（測試環境入口）與 `/apps/<code>`（舊訊息，會連到正式環境）轉成站內連結；只認這個 pattern，
 * 不對任意 URL 自動連結。前後不可緊接其他路徑或代碼字元，避免連到外部網址的一部分。
 */
const APP_PATH = /(?<![A-Za-z0-9_./:-])\/apps\/[a-z][a-z0-9_]{1,39}(?:\/test)?(?![A-Za-z0-9_/-])/g;

export function linkifyAppPaths(content: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let last = 0;
  for (const match of content.matchAll(APP_PATH)) {
    const index = match.index ?? 0;
    if (index > last) nodes.push(<Fragment key={`t${last}`}>{content.slice(last, index)}</Fragment>);
    nodes.push(
      <Link key={`l${index}`} href={match[0]} className="text-ink-2 underline">
        {match[0]}
      </Link>,
    );
    last = index + match[0].length;
  }
  if (last < content.length) nodes.push(<Fragment key={`t${last}`}>{content.slice(last)}</Fragment>);
  return nodes;
}

export function threadKey(message: ThreadMessage): string {
  return message.state === "sent" ? (message.localId ?? message.id) : message.localId;
}

/** 中欄訊息串：我／同事／Agent 標示、時間、附件 chip 與摘要；失敗的訊息有「重送」。 */
export function MessageThread({
  messages,
  hasEarlier,
  loadingEarlier,
  onLoadEarlier,
  onRetry,
  onDiscard,
  clientOptions,
}: {
  messages: ThreadMessage[];
  hasEarlier: boolean;
  loadingEarlier: boolean;
  onLoadEarlier: () => void;
  onRetry: (localId: string) => void;
  onDiscard: (localId: string) => void;
  clientOptions?: ApiClientOptions;
}) {
  const end = useRef<HTMLDivElement>(null);
  const lastKey = messages.length ? threadKey(messages[messages.length - 1]!) : null;

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [lastKey]);

  return (
    <div className="chat" role="log" aria-label="訊息" aria-live="polite">
      {hasEarlier ? (
        <div className="text-center">
          <Button variant="text" className="text-xs" onClick={onLoadEarlier} disabled={loadingEarlier}>
            {loadingEarlier ? "載入中…" : "載入較早的訊息"}
          </Button>
        </div>
      ) : null}
      {messages.length === 0 ? (
        <p className="m-auto text-center text-ink-3">還沒有訊息。在下方描述你想做的系統，或先附上需求文件。</p>
      ) : null}
      {messages.map((message) => {
        const sent = message.state === "sent";
        const from = sent ? messageFrom(message) : "me";
        const who = sent ? speakerLabel(message) : "我";
        return (
          <article
            key={threadKey(message)}
            className="msg"
            data-from={from}
            data-state={message.state}
            aria-label={`${who}的訊息`}
          >
            <span className="m">
              {who} ·{" "}
              {message.state === "sending" ? (
                "傳送中…"
              ) : (
                <time dateTime={message.created_at}>{formatTime(message.created_at)}</time>
              )}
            </span>
            {message.content ? <div className="b">{linkifyAppPaths(message.content)}</div> : null}
            {message.attachments.map((attachment) => (
              <AttachmentChip key={attachment.id} attachment={attachment} options={clientOptions} />
            ))}
            {message.state === "failed" ? (
              <div role="alert" className="flex flex-wrap items-center gap-2 self-end text-xs text-bad">
                <span>送出失敗{message.error ? `：${message.error}` : ""}</span>
                <Button variant="text" className="text-xs" onClick={() => onRetry(message.localId)}>
                  重送
                </Button>
                <Button variant="text" className="text-xs" onClick={() => onDiscard(message.localId)}>
                  捨棄
                </Button>
              </div>
            ) : null}
          </article>
        );
      })}
      <div ref={end} />
    </div>
  );
}
