"use client";

import { X } from "lucide-react";
import * as React from "react";

import { Button } from "@/components/ui/button";

/** 右側滑出面板（第 4 聯藍的設定面板）。Esc 或關閉鈕收起。 */
export function SidePanel({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const titleId = React.useId();

  React.useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-ink/30">
      <section
        role="dialog"
        aria-labelledby={titleId}
        className="flex h-full w-full max-w-[440px] flex-col overflow-y-auto border-l border-rule bg-copy4 p-5 shadow-[var(--shadow-float)]"
      >
        <div className="mb-4 flex items-start justify-between gap-3 border-b border-dashed border-rule pb-3">
          <h2 id={titleId}>{title}</h2>
          <Button variant="text" aria-label="關閉" onClick={onClose}>
            <X aria-hidden="true" />
          </Button>
        </div>
        {children}
      </section>
    </div>
  );
}
