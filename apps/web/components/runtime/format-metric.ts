/** 計數與加總：整數或後端回的 decimal 字串。字串不轉浮點數，只加千分位。 */
export function formatMetric(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "0";
  const text = String(value);
  const match = /^(-?)(\d+)(\.\d+)?$/.exec(text);
  if (!match) return text;
  const [, sign = "", integer = "0", fraction = ""] = match;
  return `${sign}${integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}${fraction}`;
}
