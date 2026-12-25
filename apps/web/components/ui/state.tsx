import * as React from "react";

import { cn } from "@/lib/utils";

/** 載入中：用 role=status 讓輔助科技唸出來。 */
export function LoadingState({ label = "載入中…", className }: { label?: string; className?: string }) {
  return (
    <div role="status" aria-live="polite" className={cn("flex items-center gap-2 text-ink-3", className)}>
      <span
        aria-hidden="true"
        className="size-3.5 animate-spin rounded-full border-2 border-rule border-t-ink motion-reduce:animate-none"
      />
      <span>{label}</span>
    </div>
  );
}

/** 錯誤：說發生什麼、怎麼辦。 */
export function ErrorState({
  title,
  children,
  action,
  className,
}: {
  title: string;
  children?: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
}) {
  return (
    <div role="alert" className={cn("border border-stamp/60 bg-bad-bg p-3 rounded-[var(--radius)]", className)}>
      <p className="font-bold text-bad">{title}</p>
      {children ? <div className="mt-1 text-ink">{children}</div> : null}
      {action ? <div className="mt-2">{action}</div> : null}
    </div>
  );
}

/** 空狀態：沒有資料就明講，不放假資料。 */
export function EmptyState({
  title = "尚未有資料",
  children,
  className,
}: {
  title?: string;
  children?: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("border border-dashed border-rule p-8 text-center rounded-[var(--radius)]", className)}>
      <p className="font-bold text-ink-2">{title}</p>
      {children ? <p className="mt-1 text-ink-3">{children}</p> : null}
    </div>
  );
}
