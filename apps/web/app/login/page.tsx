import type { Metadata } from "next";
import { Suspense } from "react";

import { LoginForm } from "@/components/auth/login-form";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "登入" };

export default function LoginPage() {
  return (
    <>
      <PageHeader title="登入" />
      {/* useSearchParams 需要 Suspense 邊界，否則整頁無法靜態產生 */}
      <Suspense fallback={null}>
        <LoginForm />
      </Suspense>
    </>
  );
}
