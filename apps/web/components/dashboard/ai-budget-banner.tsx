"use client";

import type { AiUsage } from "@jb-one/shared-types";
import { useEffect, useState } from "react";

import { useCan } from "@/components/admin/use-can";
import { getAiUsage } from "@/lib/ai-api";
import type { ApiClientOptions } from "@/lib/api-client";

/** 本月成本達這個百分比時先提醒（還沒擋） */
export const BUDGET_WARN_PERCENT = 80;

const money = (value: number) => `NT$${value.toLocaleString("zh-TW", { maximumFractionDigits: 2 })}`;

/**
 * Dashboard 的每月 AI 成本橫幅（#29）：只給有 `ai.usage.read` 的管理者（System／IT Admin、Auditor）。
 * 達上限時 `POST /ai/generate` 已在拒絕新任務（429），這裡是通知 IT Admin 的地方（Teams 通知留 Phase 6）；
 * 80% 以上先提醒。沒達到就不顯示。
 */
export function AiBudgetBanner({ clientOptions }: { clientOptions?: ApiClientOptions }) {
  const allowed = useCan("ai.usage.read");
  const [usage, setUsage] = useState<AiUsage | null>(null);

  useEffect(() => {
    if (!allowed) return;
    let cancelled = false;
    void getAiUsage(clientOptions).then((result) => {
      if (!cancelled && result.ok) setUsage(result.data);
    });
    return () => {
      cancelled = true;
    };
  }, [allowed, clientOptions]);

  if (!allowed || !usage) return null;
  const exceeded = usage.cost_twd >= usage.budget_twd;
  if (!exceeded && usage.budget_percent < BUDGET_WARN_PERCENT) return null;

  return (
    <div
      role={exceeded ? "alert" : "status"}
      className="task-error mb-5"
      data-testid="ai-budget-banner"
      data-level={exceeded ? "exceeded" : "warn"}
    >
      <strong className="block">
        {exceeded ? "本月 AI 成本已達上限，新的 AI 任務暫停受理" : `本月 AI 成本已用 ${usage.budget_percent}%`}
      </strong>
      <p className="text-sm">
        {usage.month} 已用 {money(usage.cost_twd)}／上限 {money(usage.budget_twd)}。
        {exceeded
          ? "使用者送出需求會被拒絕；請調整 AI_MONTHLY_BUDGET_TWD，或等下個月重新計算。"
          : "達到上限後將暫停受理新的 AI 任務。"}
      </p>
    </div>
  );
}
