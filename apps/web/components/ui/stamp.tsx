import * as React from "react";

import { cn } from "@/lib/utils";

export type StampTone = "ok" | "warn" | "bad" | "red" | "flat";

/** 印章：有人或 Agent 經手的狀態。全站只有這個元件允許微傾 1.5°。 */
export function Stamp({
  tone,
  className,
  ...props
}: React.ComponentProps<"span"> & { tone: StampTone }) {
  return <span data-slot="stamp" data-tone={tone} className={cn("stamp", className)} {...props} />;
}
