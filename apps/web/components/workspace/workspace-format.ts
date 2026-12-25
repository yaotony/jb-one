import type { Attachment, ConversationStatus, Message } from "@jb-one/shared-types";
import { ATTACHMENT_EXTENSIONS, ATTACHMENT_MAX_BYTES } from "@jb-one/shared-types";

import type { PillTone } from "@/components/ui/pill";

export const CONVERSATION_STATUS: Record<ConversationStatus, { label: string; tone: PillTone }> = {
  open: { label: "進行中", tone: "info" },
  waiting_user: { label: "等待你的回覆", tone: "warn" },
  completed: { label: "已完成", tone: "ok" },
  archived: { label: "已封存", tone: "gray" },
};

export type MessageFrom = "me" | "colleague" | "agent" | "system";

export function messageFrom(message: Pick<Message, "role" | "is_mine">): MessageFrom {
  if (message.role === "agent") return "agent";
  if (message.role === "system") return "system";
  return message.is_mine ? "me" : "colleague";
}

/** 訊息標頭：我／同事名字／Agent 代碼／系統。 */
export function speakerLabel(message: Pick<Message, "role" | "is_mine" | "author" | "agent_code">): string {
  const from = messageFrom(message);
  if (from === "me") return "我";
  if (from === "agent") return message.agent_code ? `Agent ${message.agent_code}` : "Agent";
  if (from === "system") return "系統";
  return message.author?.username ?? "同事";
}

const pad = (n: number) => String(n).padStart(2, "0");

/** 今天只顯示時:分，其他日子加上月/日（本機時區）。 */
export function formatTime(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const sameDay =
    date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth() && date.getDate() === now.getDate();
  return sameDay ? time : `${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${time}`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function extensionLabel(attachment: Pick<Attachment, "filename">): string {
  const dot = attachment.filename.lastIndexOf(".");
  return dot >= 0 ? attachment.filename.slice(dot + 1).toUpperCase().slice(0, 5) : "FILE";
}

/** 送出前先在前端擋白名單與大小（後端仍會再檢查一次）。回傳錯誤訊息或 null。 */
export function checkFile(file: Pick<File, "name" | "size">): string | null {
  const lower = file.name.toLowerCase();
  if (!ATTACHMENT_EXTENSIONS.some((ext) => lower.endsWith(ext))) {
    return "不支援這種檔案類型；可上傳 PDF、Word、Excel、圖片或純文字檔。";
  }
  if (file.size > ATTACHMENT_MAX_BYTES) return "檔案超過 20 MB 上限，請壓縮或分割後再上傳。";
  if (file.size === 0) return "檔案是空的。";
  return null;
}

export const ACCEPT_ATTRIBUTE = ATTACHMENT_EXTENSIONS.join(",");
