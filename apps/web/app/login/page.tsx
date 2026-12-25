import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { Copy } from "@/components/ui/copy";
import { Input, Label } from "@/components/ui/field";

export const metadata: Metadata = { title: "登入" };

/** 靜態版：尚未接 API（登入由 #9、#10 接上），送出與 Microsoft 登入按鈕都停用。 */
export default function LoginPage() {
  return (
    <>
      <PageHeader title="登入" />
      <Copy paper="white" className="max-w-sm">
        <form className="space-y-3" aria-label="帳號密碼登入">
          <div>
            <Label htmlFor="login-email">電子郵件</Label>
            <Input id="login-email" name="email" type="email" autoComplete="username" />
          </div>
          <div>
            <Label htmlFor="login-password">密碼</Label>
            <Input id="login-password" name="password" type="password" autoComplete="current-password" />
          </div>
          <Button type="submit" className="w-full" disabled>
            登入
          </Button>
        </form>
        <hr className="tear my-4" />
        <Button variant="secondary" className="w-full" disabled>
          使用 Microsoft 公司帳號登入
        </Button>
        <p className="mt-3 text-xs text-ink-3">登入功能尚未開放。</p>
      </Copy>
    </>
  );
}
