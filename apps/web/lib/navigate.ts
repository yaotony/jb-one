/**
 * 整頁導向（不經過 Next 的 client router）。`router.push` 在 `next start` 下偶爾停在原頁
 * （建立專案 201 後畫面卡在「建立中…」，#162），這種「寫入成功後一定要換頁」的地方用它。
 */
export function navigateFullPage(path: string): void {
  window.location.assign(path);
}
