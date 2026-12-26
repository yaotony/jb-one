import { redirect } from "next/navigation";

/** 維運中心入口：進系統監控；沒有該權限的人從側欄選其他頁。 */
export default function OpsIndexPage() {
  redirect("/ops/monitoring");
}
