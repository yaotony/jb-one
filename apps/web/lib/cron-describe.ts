/**
 * 5 欄位 cron 轉成人話（排程管理頁、流程詳情用）。只處理常見寫法，其他列出各欄位；
 * 真正的驗證在後端（`normalize_cron`），這裡格式不對時回 `{ ok: false }`。
 */

export type CronDescription = { ok: true; text: string } | { ok: false; error: string };

const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六", "日"];
const FIELD = /^[0-9*/,-]+$/;
const NUMBER = /^\d+$/;

const pad = (value: string) => value.padStart(2, "0");

export function describeCron(expr: string): CronDescription {
  const parts = expr.trim().split(/\s+/).filter(Boolean);
  if (parts.length !== 5 || !parts.every((part) => FIELD.test(part))) {
    return { ok: false, error: "cron 格式錯誤：需要 5 個欄位（分 時 日 月 週）" };
  }
  const [minute, hour, day, month, weekday] = parts as [string, string, string, string, string];
  const everyDay = day === "*" && month === "*";

  if (minute === "*" && hour === "*" && everyDay && weekday === "*") return { ok: true, text: "每分鐘" };
  const stepMinute = /^\*\/(\d+)$/.exec(minute);
  if (stepMinute && hour === "*" && everyDay && weekday === "*") {
    return { ok: true, text: `每 ${Number(stepMinute[1])} 分鐘` };
  }
  if (NUMBER.test(minute) && NUMBER.test(hour)) {
    const time = `${pad(hour)}:${pad(minute)}`;
    if (everyDay && weekday === "*") return { ok: true, text: `每天 ${time}` };
    if (everyDay && NUMBER.test(weekday) && Number(weekday) <= 7) {
      return { ok: true, text: `每週${WEEKDAYS[Number(weekday)]} ${time}` };
    }
    if (everyDay && weekday === "1-5") return { ok: true, text: `每週一至週五 ${time}` };
    if (NUMBER.test(day) && month === "*" && weekday === "*") return { ok: true, text: `每月 ${Number(day)} 日 ${time}` };
  }
  return { ok: true, text: `分：${minute}，時：${hour}，日：${day}，月：${month}，週：${weekday}` };
}
