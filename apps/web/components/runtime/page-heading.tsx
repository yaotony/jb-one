import * as React from "react";

/** 頁面標題列：標題在左，主要動作（例如「新增」）在右，底部撕線。 */
export function PageHeading({
  title,
  caption,
  actions,
}: {
  title: React.ReactNode;
  caption?: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3 border-b border-dashed border-rule pb-3">
      <div>
        {caption ? <p className="text-[12.5px] text-ink-2">{caption}</p> : null}
        <h1>{title}</h1>
      </div>
      {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
    </div>
  );
}
