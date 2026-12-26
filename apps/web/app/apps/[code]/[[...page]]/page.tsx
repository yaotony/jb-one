import type { Metadata } from "next";

import { RuntimeShell } from "@/components/runtime/runtime-shell";

export const metadata: Metadata = { title: "應用（測試環境）" };

export default async function RuntimeAppPage({ params }: { params: Promise<{ code: string; page?: string[] }> }) {
  const { code, page } = await params;
  return <RuntimeShell code={code} pageCode={page?.[0]} recordId={page?.[1]} />;
}
