import { Copy } from "@/components/ui/copy";

/** ADR-0010 的可見範圍表，放在專案頁右側。 */
const ROWS: { who: string; what: string }[] = [
  { who: "專案 Owner、被加入的專案成員", what: "依成員角色讀寫" },
  { who: "專案所屬部門（含下層部門）的 Department Admin", what: "讀寫" },
  { who: "System Admin、IT Admin", what: "讀寫" },
  { who: "Auditor", what: "唯讀" },
  { who: "其他人（包括同部門的一般員工）", what: "看不到" },
];

export function VisibilityPanel() {
  return (
    <Copy paper="blue" aria-labelledby="visibility-title" data-testid="visibility-panel">
      <h2 id="visibility-title">誰看得到這個專案</h2>
      <table className="mt-2 w-full border-collapse text-left">
        <thead>
          <tr className="text-xs text-ink-2">
            <th scope="col" className="py-1.5 pr-3 font-medium">對象</th>
            <th scope="col" className="py-1.5 font-medium">權限</th>
          </tr>
        </thead>
        <tbody>
          {ROWS.map((row) => (
            <tr key={row.who} className="border-t border-dashed border-rule align-top">
              <td className="py-2 pr-3">{row.who}</td>
              <td className="py-2 whitespace-nowrap">{row.what}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 text-xs text-ink-3">
        這裡管的是開發工作空間。應用做好之後誰能使用，由應用自己的權限決定，兩者互不影響。
      </p>
    </Copy>
  );
}
