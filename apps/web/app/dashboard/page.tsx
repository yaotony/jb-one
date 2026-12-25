import type { Metadata } from "next";

import { AiBudgetBanner } from "@/components/dashboard/ai-budget-banner";
import { DashboardFigures } from "@/components/dashboard/dashboard-figures";
import { HealthCard } from "@/components/health/health-card";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "儀表板" };

export default function DashboardPage() {
  return (
    <>
      <PageHeader title="儀表板" />
      <AiBudgetBanner />
      <DashboardFigures />
      <HealthCard />
    </>
  );
}
