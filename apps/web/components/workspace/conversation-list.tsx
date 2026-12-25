"use client";

import type { Conversation } from "@jb-one/shared-types";
import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { CONVERSATION_STATUS, formatTime } from "./workspace-format";

/** 左欄：本專案的對話列表（新增、改名、狀態 pill、最後更新）。 */
export function ConversationList({
  conversations,
  selectedId,
  canWrite,
  busy,
  onSelect,
  onCreate,
  onRename,
  onToggleArchive,
}: {
  conversations: Conversation[];
  selectedId: string | null;
  canWrite: boolean;
  busy: boolean;
  onSelect: (id: string) => void;
  onCreate: (title: string) => Promise<boolean>;
  onRename: (id: string, title: string) => Promise<boolean>;
  onToggleArchive: (conversation: Conversation) => void;
}) {
  const [creating, setCreating] = useState(false);
  const [title, setTitle] = useState("");
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");

  const submitCreate = async (event: FormEvent) => {
    event.preventDefault();
    const value = title.trim();
    if (!value) return;
    if (await onCreate(value)) {
      setTitle("");
      setCreating(false);
    }
  };

  const submitRename = async (event: FormEvent) => {
    event.preventDefault();
    const value = renameValue.trim();
    if (!renamingId || !value) return;
    if (await onRename(renamingId, value)) setRenamingId(null);
  };

  const selected = conversations.find((c) => c.id === selectedId) ?? null;

  return (
    <Copy paper="white" className="ws-list-pane" id="ws-pane-list" aria-labelledby="ws-list-title">
      <div className="ws-head">
        <h2 id="ws-list-title">對話</h2>
        <span className="ws-tag">{conversations.length}</span>
        {canWrite && !creating ? (
          <Button variant="secondary" className="px-2.5 py-1 text-xs" onClick={() => setCreating(true)} disabled={busy}>
            新增對話
          </Button>
        ) : null}
      </div>

      {creating ? (
        <form className="space-y-2 border-b border-dashed border-rule p-3" aria-label="新增對話" onSubmit={submitCreate}>
          <Label htmlFor="new-conversation-title">對話標題</Label>
          <Input
            id="new-conversation-title"
            value={title}
            maxLength={200}
            autoFocus
            placeholder="例如：請假流程需求"
            onChange={(e) => setTitle(e.target.value)}
          />
          <div className="flex gap-2">
            <Button type="submit" className="px-2.5 py-1 text-xs" disabled={busy || !title.trim()}>
              建立
            </Button>
            <Button variant="text" className="text-xs" onClick={() => setCreating(false)} disabled={busy}>
              取消
            </Button>
          </div>
        </form>
      ) : null}

      {conversations.length === 0 ? (
        <p className="p-4 text-ink-3">
          {canWrite ? "還沒有對話。按「新增對話」開始描述你的需求。" : "這個專案還沒有對話。"}
        </p>
      ) : (
        <ul className="ws-list" aria-label="對話列表">
          {conversations.map((conversation) => {
            const status = CONVERSATION_STATUS[conversation.status] ?? CONVERSATION_STATUS.open;
            const updated = conversation.last_message_at ?? conversation.created_at;
            return (
              <li key={conversation.id}>
                <button
                  type="button"
                  className="ws-list-item"
                  aria-current={conversation.id === selectedId ? "true" : undefined}
                  onClick={() => onSelect(conversation.id)}
                >
                  <span className="t">{conversation.title}</span>
                  <span className="s">
                    <Pill tone={status.tone}>{status.label}</Pill>
                    <time className="data" dateTime={updated}>
                      {formatTime(updated)}
                    </time>
                    <span className="data">{conversation.message_count} 則</span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}

      {canWrite && selected ? (
        <div className="mt-auto border-t border-dashed border-rule p-3">
          {renamingId === selected.id ? (
            <form className="space-y-2" aria-label="重新命名對話" onSubmit={submitRename}>
              <Label htmlFor="rename-conversation">新標題</Label>
              <Input
                id="rename-conversation"
                value={renameValue}
                maxLength={200}
                autoFocus
                onChange={(e) => setRenameValue(e.target.value)}
              />
              <div className="flex gap-2">
                <Button type="submit" className="px-2.5 py-1 text-xs" disabled={busy || !renameValue.trim()}>
                  儲存
                </Button>
                <Button variant="text" className="text-xs" onClick={() => setRenamingId(null)} disabled={busy}>
                  取消
                </Button>
              </div>
            </form>
          ) : (
            <div className="flex flex-wrap gap-2">
              <Button
                variant="text"
                className="text-xs"
                disabled={busy}
                onClick={() => {
                  setRenamingId(selected.id);
                  setRenameValue(selected.title);
                }}
              >
                重新命名
              </Button>
              <Button variant="text" className="text-xs" disabled={busy} onClick={() => onToggleArchive(selected)}>
                {selected.status === "archived" ? "取消封存" : "封存對話"}
              </Button>
            </div>
          )}
        </div>
      ) : null}
    </Copy>
  );
}
