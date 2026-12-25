import type { Metadata } from "next";
import Link from "next/link";

import { PageHeader } from "@/components/layout/page-header";
import { Copy } from "@/components/ui/copy";

export const metadata: Metadata = { title: "首頁" };

export default function HomePage() {
  return (
    <>
      <PageHeader title="JB One" description="企業內用自然語言提出需求，由 AI Agent 團隊完成開發與部署。" />
      <Copy paper="white">
        <h2>目前進度</h2>
        <p className="mt-1 text-ink-3">
          平台處於 Phase 0（工程底座）。到
          <Link href="/dashboard" className="mx-1 text-ink-2 underline">
            儀表板
          </Link>
          可以查看後端服務是否就緒。
        </p>
      </Copy>
    </>
  );
}
