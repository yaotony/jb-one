import * as React from "react";

import { cn } from "@/lib/utils";

/** 管理頁表格：欄頭複寫色 12px、列間虛線、hover 第 4 聯藍；數字欄右對齊等寬。 */
export function Table({ className, ...props }: React.ComponentProps<"table">) {
  return (
    <div className="overflow-x-auto border border-rule bg-paper rounded-[var(--radius)]">
      <table className={cn("w-full border-collapse text-left", className)} {...props} />
    </div>
  );
}

export function Th({
  className,
  numeric,
  ...props
}: React.ComponentProps<"th"> & { numeric?: boolean }) {
  return (
    <th
      scope="col"
      className={cn(
        "whitespace-nowrap border-b border-rule px-3 py-2 text-[12px] font-medium text-ink-2",
        numeric && "text-right",
        className,
      )}
      {...props}
    />
  );
}

export function Tr({ className, ...props }: React.ComponentProps<"tr">) {
  return (
    <tr
      className={cn("group border-b border-dashed border-rule last:border-b-0 hover:bg-copy4", className)}
      {...props}
    />
  );
}

export function Td({
  className,
  numeric,
  ...props
}: React.ComponentProps<"td"> & { numeric?: boolean }) {
  return (
    <td
      className={cn("px-3 py-2 align-middle", numeric && "data text-right", className)}
      {...props}
    />
  );
}

/** 列操作：平常看不見，hover 或鍵盤聚焦到該列才出現。 */
export function RowActions({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      className={cn(
        "flex justify-end gap-1 opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 max-tablet:opacity-100",
        className,
      )}
      {...props}
    />
  );
}
