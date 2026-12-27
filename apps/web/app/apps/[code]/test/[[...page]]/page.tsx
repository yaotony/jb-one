import type { Metadata } from "next";

import { RuntimeShell } from "@/components/runtime/runtime-shell";

export const metadata: Metadata = { title: "應用（測試環境）" };

/** 測試環境：`/apps/{code}/test/...`（Next.js 靜態段 `test` 優先於上層的可選 catch-all；DSL 已保留 `test` 為頁面代碼）。 */
export default async function RuntimeTestAppPage({
  params,
}: {
  params: Promise<{ code: string; page?: string[] }>;
}) {
  const { code, page } = await params;
  return <RuntimeShell code={code} environment="test" pageCode={page?.[0]} recordId={page?.[1]} />;
}
