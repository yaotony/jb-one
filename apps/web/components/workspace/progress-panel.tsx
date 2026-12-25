import type { Conversation } from "@jb-one/shared-types";
import type { ReactNode } from "react";

import { Copy } from "@/components/ui/copy";

/**
 * 右欄「進度與產出」。這張票（#26）沒有 AI，只放空狀態；
 * 之後的票（#27）在 `children` 放任務進度（`.order`、`.progress-list`）與產出文件，
 * 有內容時就不顯示空狀態。
 */
export function ProgressPanel({
  conversation,
  children,
}: {
  conversation: Conversation | null;
  children?: ReactNode;
}) {
  return (
    <Copy
      paper="yellow"
      className="ws-progress"
      id="ws-pane-progress"
      aria-labelledby="ws-progress-title"
      data-testid="workspace-progress"
    >
      <div className="ws-head">
        <h2 id="ws-progress-title">進度與產出</h2>
        {conversation ? <span className="ws-tag">{conversation.title}</span> : null}
      </div>
      {children ?? (
        <p className="p-4 text-ink-3" data-testid="progress-empty">
          送出需求後會在這裡看到 AI 的進度
        </p>
      )}
    </Copy>
  );
}
