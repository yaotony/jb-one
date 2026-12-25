import * as React from "react";

import { cn } from "@/lib/utils";

export type PillTone = "ok" | "warn" | "bad" | "info" | "gray";

/** 膠囊：表格與列表裡的系統狀態；前面的圓點由 CSS 畫。 */
export function Pill({
  tone,
  className,
  ...props
}: React.ComponentProps<"span"> & { tone: PillTone }) {
  return <span data-slot="pill" data-tone={tone} className={cn("pill", className)} {...props} />;
}
