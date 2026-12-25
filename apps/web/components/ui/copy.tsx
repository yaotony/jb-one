import * as React from "react";

import { cn } from "@/lib/utils";

export type CopyPaper = "white" | "pink" | "yellow" | "blue";

/** 區域容器：以紙色（第 1～4 聯）區分用途，不在它裡面再疊一層卡片。 */
export function Copy({
  paper = "white",
  className,
  ...props
}: React.ComponentProps<"section"> & { paper?: CopyPaper }) {
  return <section data-slot="copy" data-paper={paper} className={cn("copy", className)} {...props} />;
}
