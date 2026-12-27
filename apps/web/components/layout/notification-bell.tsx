"use client";

import type { NotificationItem } from "@jb-one/shared-types";
import { Bell } from "lucide-react";
import { useRouter } from "next/navigation";
import * as React from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { listNotifications, markAllNotificationsRead, markNotificationRead } from "@/lib/notifications-api";
import { cn } from "@/lib/utils";

const REFRESH_MS = 60_000;
const LIST_SIZE = 10;

/** 通知要導去哪一頁；沒有可去的地方回 null。 */
export function notificationTarget(item: Pick<NotificationItem, "resource_type" | "resource_id" | "link">): string | null {
  const id = item.resource_id ? encodeURIComponent(item.resource_id) : null;
  if (id) {
    if (item.resource_type === "release_request") return `/applications/releases/${id}`;
    if (item.resource_type === "incident") return `/ops/incidents/${id}`;
    if (item.resource_type === "application") return `/applications/${id}?tab=releases`;
  }
  // 站內路徑才導頁（不跟隨外部網址）
  if (item.link && item.link.startsWith("/") && !item.link.startsWith("//")) return item.link;
  return null;
}

export function badgeText(unread: number): string {
  return unread > 99 ? "99+" : String(unread);
}

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/**
 * 頁首通知鈴鐺：未讀數徽章（`meta.unread`）、每 60 秒與視窗取得焦點時更新、
 * 下拉列表最近 10 則（點一則＝標記已讀並導頁）、全部已讀。未登入或請求失敗時安靜處理。
 */
export function NotificationBell() {
  const { status } = useAuth();
  const router = useRouter();
  const [items, setItems] = React.useState<NotificationItem[]>([]);
  const [unread, setUnread] = React.useState(0);
  const [open, setOpen] = React.useState(false);
  const rootRef = React.useRef<HTMLDivElement>(null);
  const panelId = React.useId();
  const authenticated = status === "authenticated";

  const refresh = React.useCallback(async () => {
    try {
      const result = await listNotifications({ pageSize: LIST_SIZE });
      if (!result.ok) return;
      setItems(result.data);
      setUnread(Number(result.meta.unread ?? 0) || 0);
    } catch {
      // 靜默：鈴鐺壞了不影響頁面
    }
  }, []);

  React.useEffect(() => {
    if (!authenticated) return;
    // 載入時先取一次（排到下一個 tick，不在 effect 本體同步 setState）
    const first = setTimeout(() => void refresh(), 0);
    const timer = setInterval(() => void refresh(), REFRESH_MS);
    const onFocus = () => void refresh();
    const onVisible = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [authenticated, refresh]);

  React.useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    const onPointer = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onPointer);
    };
  }, [open]);

  function onSelect(item: NotificationItem) {
    setOpen(false);
    if (item.read_at === null) {
      setItems((current) => current.map((row) => (row.id === item.id ? { ...row, read_at: new Date().toISOString() } : row)));
      setUnread((count) => Math.max(0, count - 1));
      void markNotificationRead(item.id)
        .then((result) => {
          if (!result.ok) void refresh();
        })
        .catch(() => void refresh());
    }
    const target = notificationTarget(item);
    if (target) router.push(target);
  }

  function onReadAll() {
    const now = new Date().toISOString();
    setItems((current) => current.map((row) => (row.read_at === null ? { ...row, read_at: now } : row)));
    setUnread(0);
    void markAllNotificationsRead()
      .then((result) => {
        if (!result.ok) void refresh();
      })
      .catch(() => void refresh());
  }

  const label = unread > 0 ? `通知（${unread} 則未讀）` : "通知";

  return (
    <div ref={rootRef} className="relative">
      <Button
        variant="text"
        aria-label={label}
        aria-expanded={open}
        aria-controls={panelId}
        aria-haspopup="true"
        disabled={!authenticated}
        className="relative"
        onClick={() => setOpen((value) => !value)}
      >
        <Bell aria-hidden="true" />
        {unread > 0 ? (
          <span
            data-testid="notification-badge"
            aria-hidden="true"
            className="data absolute -right-0.5 -top-0.5 min-w-4 rounded-full bg-stamp px-1 text-center text-[10px] leading-4 text-white"
          >
            {badgeText(unread)}
          </span>
        ) : null}
      </Button>

      {open ? (
        <div
          id={panelId}
          role="region"
          aria-label="通知列表"
          className="absolute right-0 z-20 mt-1 w-80 max-w-[90vw] rounded-[var(--radius)] border border-rule bg-paper shadow-[var(--shadow-float)]"
        >
          <div className="flex items-center justify-between gap-2 border-b border-dashed border-rule px-3 py-2">
            <p className="font-bold">通知</p>
            <Button variant="text" disabled={unread === 0} onClick={onReadAll}>
              全部已讀
            </Button>
          </div>
          {items.length === 0 ? (
            <p className="px-3 py-6 text-center text-ink-3">目前沒有通知</p>
          ) : (
            <ul className="max-h-96 overflow-y-auto">
              {items.map((item) => {
                const isUnread = item.read_at === null;
                return (
                  <li key={item.id} className="border-b border-dashed border-rule last:border-b-0">
                    <button
                      type="button"
                      data-unread={isUnread}
                      onClick={() => onSelect(item)}
                      className={cn(
                        "block w-full px-3 py-2 text-left hover:bg-copy4",
                        isUnread ? "bg-copy3 font-bold" : "text-ink-2",
                      )}
                    >
                      <span className="flex items-center gap-1.5">
                        {isUnread ? <span className="sr-only">未讀：</span> : null}
                        {item.title}
                      </span>
                      {item.body ? <span className="block truncate font-normal text-ink-3">{item.body}</span> : null}
                      <span className="data block text-[12px] font-normal text-ink-3">{formatTime(item.created_at)}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      ) : null}
    </div>
  );
}
