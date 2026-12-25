// build 後處理：把 icon 複製進每個節點的 dist 目錄（n8n 以節點檔所在目錄解析 file:jbOne.svg），
// 並檢查編譯結果沒有 require('n8n-workflow')（節點裝在 ~/.n8n/nodes 底下，沒有這個套件可載入）。
const fs = require('fs');
const path = require('path');

const distNodes = path.join(__dirname, '..', 'dist', 'nodes');
const icon = path.join(__dirname, '..', 'assets', 'jbOne.svg');

for (const entry of fs.readdirSync(distNodes, { withFileTypes: true })) {
  if (entry.isDirectory() && entry.name !== 'shared') {
    fs.copyFileSync(icon, path.join(distNodes, entry.name, 'jbOne.svg'));
  }
}

const walk = (dir) =>
  fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = path.join(dir, e.name);
    return e.isDirectory() ? walk(p) : [p];
  });
for (const file of walk(path.join(__dirname, '..', 'dist')).filter((f) => f.endsWith('.js'))) {
  if (/require\(["']n8n-workflow["']\)/.test(fs.readFileSync(file, 'utf8'))) {
    throw new Error(`${file} 不可以 require n8n-workflow`);
  }
}
