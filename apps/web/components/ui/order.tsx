import * as React from "react";

import { cn } from "@/lib/utils";
import { Stamp } from "./stamp";

export type OrderStage = "done" | "doing" | "pending";

export interface OrderStep {
  id: string;
  /** 經手人（Agent 或人），等寬小字 */
  who: string;
  /** 這一格的工作 */
  what: string;
  stage: OrderStage;
}

const STAGE_LABEL: Record<OrderStage, string> = {
  done: "完成",
  doing: "處理中",
  pending: "等待中",
};

/**
 * 工單：橫向格子，每格一個經手人與工作。
 * done 第 3 聯黃並蓋章；doing 第 2 聯粉、底部虛線在走（reduced-motion 停止）；pending 留白。
 */
export function Order({
  steps,
  className,
  ...props
}: React.ComponentProps<"ol"> & { steps: OrderStep[] }) {
  return (
    <ol data-slot="order" className={cn("order", className)} {...props}>
      {steps.map((step) => (
        <li key={step.id} className="order-cell" data-stage={step.stage}>
          <div className="order-who">{step.who}</div>
          <div className="order-what">{step.what}</div>
          <div className="mt-1.5 min-h-6">
            {step.stage === "done" ? (
              <Stamp tone="ok">{STAGE_LABEL.done}</Stamp>
            ) : (
              <span className="text-xs text-ink-3">{STAGE_LABEL[step.stage]}</span>
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}
