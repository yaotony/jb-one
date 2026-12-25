"use client";

import type { Attachment } from "@jb-one/shared-types";
import { Paperclip } from "lucide-react";
import { useEffect, useState } from "react";

import type { ApiClientOptions } from "@/lib/api-client";
import { fetchAttachmentBlob } from "@/lib/conversations-api";
import { extensionLabel, formatBytes } from "./workspace-format";

/** 縮圖要帶 Bearer，所以抓成 Blob 再轉 object URL；卸載時釋放。 */
function Thumbnail({ attachment, options }: { attachment: Attachment; options?: ApiClientOptions }) {
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    if (!attachment.has_thumbnail || typeof URL.createObjectURL !== "function") return;
    let url: string | null = null;
    let cancelled = false;
    void fetchAttachmentBlob(attachment.id, "thumbnail", options).then((result) => {
      if (cancelled || !result.ok) return;
      url = URL.createObjectURL(result.blob);
      setSrc(url);
    });
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [attachment.id, attachment.has_thumbnail, options]);

  if (!src) return null;
  // eslint-disable-next-line @next/next/no-img-element -- object URL，不經過 next/image
  return <img src={src} alt={`${attachment.filename} 縮圖`} className="att-thumb" />;
}

/** 訊息下方的附件：檔名、類型、大小、下載；有抽出文字時顯示前 300 字摘要。 */
export function AttachmentChip({ attachment, options }: { attachment: Attachment; options?: ApiClientOptions }) {
  const [error, setError] = useState<string | null>(null);

  const download = async () => {
    setError(null);
    const result = await fetchAttachmentBlob(attachment.id, "file", options);
    if (!result.ok) {
      setError(result.status === 404 ? "檔案不存在或你沒有權限。" : "下載失敗，請稍後再試。");
      return;
    }
    const url = URL.createObjectURL(result.blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = attachment.filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <div className="att" data-testid="attachment-chip">
      <div className="att-row">
        <span className="att-ext">{extensionLabel(attachment)}</span>
        <button
          type="button"
          className="att-name text-left text-ink-2 underline-offset-2 hover:underline"
          onClick={() => void download()}
          aria-label={`下載 ${attachment.filename}`}
          title={attachment.filename}
        >
          {attachment.filename}
        </button>
        <span className="data ml-auto shrink-0 text-ink-3">{formatBytes(attachment.size_bytes)}</span>
      </div>
      <Thumbnail attachment={attachment} options={options} />
      {attachment.excerpt ? (
        <p className="att-excerpt" data-testid="attachment-excerpt">
          {attachment.excerpt}
          {attachment.excerpt.length >= 300 ? "…" : ""}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-xs text-bad">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export function PendingAttachmentIcon() {
  return <Paperclip aria-hidden="true" className="size-3.5 shrink-0 text-ink-3" />;
}
