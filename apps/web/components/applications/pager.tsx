"use client";

import { Button } from "@/components/ui/button";

/** 表格下方的分頁：上一頁／下一頁與「第 x 頁，共 n 筆」。只有一頁以內且沒資料時不顯示。 */
export function Pager({
  page,
  pageSize,
  total,
  onPage,
}: {
  page: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
}) {
  if (total <= 0) return null;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  return (
    <nav aria-label="分頁" className="mt-3 flex items-center justify-between gap-3">
      <p className="text-ink-3">
        第 <span className="data">{page}</span> 頁，共 <span className="data">{total}</span> 筆
      </p>
      <div className="flex gap-2">
        <Button variant="secondary" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          上一頁
        </Button>
        <Button variant="secondary" disabled={page >= pageCount} onClick={() => onPage(page + 1)}>
          下一頁
        </Button>
      </div>
    </nav>
  );
}
