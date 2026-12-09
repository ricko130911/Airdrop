// Laporan pembuka per aset/harga + setelan OPENER_ASSETS (default: semua aset).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { collectOpener, summarizeOpener, formatOpener } from '../src/openerreport.js';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';

const now = Date.UTC(2026, 11, 9, 5, 0); // 12:00 WIB
const iso = (ms) => new Date(ms).toISOString();

function account(name, rows) {
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), `unh-pembuka-${name}-`));
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  return { name, logDir };
}
const order = (marketId, price, prob, strategy = 'opener') => ({ kind: 'order', live: true, ts: iso(now - 7200_000), marketId, strategy, price, prob, secondsLeft: 150, quantity: 2 });
const settle = (marketId, asset, endMs, side, price, outcomeUp, extra = {}) => ({
  kind: 'settle',
  v: 3,
  live: true,
  ts: iso(endMs + 30_000),
  marketId,
  asset,
  endMs,
  durationSec: 300,
  outcomeUp,
  paper: { side, quantity: 2, price, fee: 0, strategy: 'opener', ...extra },
});

test('collectOpener + summarizeOpener + formatOpener: per aset, harga, yakin vs menang', () => {
  const a1 = account('Akun1', [
    order('B1', 0.8, 0.9),
    settle('B1', 'BTC', now - 3600_000, 'up', 0.8, 1),
    order('C1', 0.6, 0.95),
    settle('C1', 'CC', now - 3000_000, 'down', 0.6, 1), // kalah
    order('C2', 0.88, 0.93),
    // Market juga dibeli bot lain: pakai bagian bot sendiri (own)
    settle('C2', 'CC', now - 2000_000, 'up', 0.85, 1, { quantity: 5, official: { cost: 4.25, payout: 5, pnl: 0.75, rows: 1 }, own: { side: 'up', quantity: 2, cost: 1.76 } }),
    settle('S1', 'SOL', now - 1000_000, 'up', 0.9, 1, { strategy: 'sniper' }), // bukan pembuka
    settle('OLD', 'BTC', now - 9 * 86_400_000, 'up', 0.8, 0), // di luar jendela
  ]);
  const a2 = account('Akun2', [order('C1', 0.6, 0.95), settle('C1', 'CC', now - 3000_000, 'down', 0.6, 1)]);
  const trades = collectOpener([a1, a2], now - 7 * 86_400_000);
  assert.equal(trades.length, 4);
  const c2 = trades.find((t) => t.marketId === 'C2');
  assert.ok(Math.abs(c2.pnl - (2 - 1.76)) < 1e-9);
  assert.equal(c2.price, 0.88); // harga order pembuka
  const sum = summarizeOpener(trades);
  assert.equal(sum.total.n, 4);
  assert.deepEqual([sum.asset.get('CC').n, sum.asset.get('CC').wins], [3, 1]);
  assert.ok(Math.abs(sum.asset.get('CC').pnl - (-1.2 - 1.2 + 0.24)) < 1e-9);
  assert.equal(sum.assetBucket.get('CC 0.50-0.70').n, 2);
  assert.equal(sum.bucket.get('0.85+').n, 1);

  const txt = formatOpener(sum, { hours: 168, minN: 3 });
  assert.match(txt, /HASIL PEMBUKA 168 jam/);
  assert.match(txt, /CC\s+3 posisi · menang  33% · yakin model  94% · harga rata² 0\.69 ·  -\$2\.16/);
  assert.match(txt, /CC 0\.50-0\.70\s+2 posisi · menang   0%/);
  assert.match(txt, /Rugi dengan data cukup \(>= 3 posisi\): CC\. Bisa dikeluarkan dari pembuka saja dengan OPENER_ASSETS=BTC/);
  assert.match(txt, /Data masih sedikit \(< 3 posisi\): BTC/);
  assert.match(formatOpener(summarizeOpener([]), { hours: 24 }), /Belum ada posisi pembuka/);
});

test('OPENER_ASSETS: kosong = semua aset; diisi = pembuka hanya di aset itu', async () => {
  assert.deepEqual(loadConfig().openerAssets, []);
  const run = async (openerAssets) => {
    const bot = new Bot({ cfg: { ...loadConfig(), dryRun: true, openerEnabled: true, openerAssets, logDir: fs.mkdtempSync(path.join(os.tmpdir(), 'unh-oa-')) }, api: {}, prices: { setAssetSource() {} }, log: { info() {}, warn() {}, error() {}, debug() {}, journal() {} } });
    const entry = { asset: 'CC', market: { id: 'X' }, type: 'ORDER_BOOK' };
    await bot.handleOpener(entry, 150, { dataOk: false, pUp: 0.9 }, 0.9, '[CC]', '', 100);
    return entry.lastDecision;
  };
  assert.equal(await run(['BTC', 'ETH', 'SOL']), 'pembuka: CC tidak termasuk OPENER_ASSETS (BTC,ETH,SOL)');
  assert.equal(await run([]), 'pembuka: data per detik belum lengkap'); // lanjut ke pemeriksaan biasa
});
