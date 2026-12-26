import * as fs from 'fs';
import * as path from 'path';
import { internalSign, verifyWebhook, webhookSign } from '../nodes/shared';

const K = 'k'.repeat(32);

describe('固定向量', () => {
  it('內部簽章', () => {
    expect(
      internalSign(K, '1700000000', 'POST', '/api/v1/notifications/render', '{"a":1}'),
    ).toBe('46e5198d839ab75720cd98b49dbb7338a48996d0444fd3925d9239864751c890');
  });
  it('webhook 簽章', () => {
    expect(
      webhookSign(K, '1700000000', '{"event_id":"00000000-0000-0000-0000-000000000001"}'),
    ).toBe('sha256=b779f524886f300587117042475be5b5a6c735af2327234f24480f197f54f059');
  });
});

describe('verifyWebhook', () => {
  const raw = '{"a":1}';
  const sig = webhookSign(K, '1700000000', raw);
  it('正確簽章通過', () => {
    expect(verifyWebhook(K, '1700000000', sig, raw, 1700000100).ok).toBe(true);
  });
  it('時間差超過 300 秒失敗', () => {
    expect(verifyWebhook(K, '1700000000', sig, raw, 1700000301).ok).toBe(false);
  });
  it('長度不同直接失敗', () => {
    expect(verifyWebhook(K, '1700000000', 'sha256=abc', raw, 1700000000).ok).toBe(false);
  });
  it('佔位 secret 失敗', () => {
    expect(verifyWebhook('__JB_ONE_WEBHOOK_SECRET__', '1700000000', sig, raw, 1700000000).ok).toBe(
      false,
    );
  });
});

describe('build 產物', () => {
  it('dist 不 require n8n-workflow（有 dist 才檢查）', () => {
    const dist = path.join(__dirname, '..', 'dist');
    if (!fs.existsSync(dist)) return;
    const walk = (d: string): string[] =>
      fs.readdirSync(d, { withFileTypes: true }).flatMap((e) => {
        const p = path.join(d, e.name);
        return e.isDirectory() ? walk(p) : [p];
      });
    for (const f of walk(dist).filter((x) => x.endsWith('.js'))) {
      expect(fs.readFileSync(f, 'utf8')).not.toMatch(/require\(["']n8n-workflow["']\)/);
    }
  });
});
