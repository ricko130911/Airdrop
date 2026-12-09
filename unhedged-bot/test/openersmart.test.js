// Pembuka pintar: taruhan dinaikkan hanya di kelompok aset x harga yang terbukti untung (gabungan semua akun).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { groupStats, smartScale, smartUsd, simulateSmart, OpenerSmart, formatSmart } from '../src/openersmart.js';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';

const DAY = 86_400_000;
const now = Date.UTC(2026, 11, 9, 5, 0);

/** n posisi pembuka dengan `wins` menang, harga `price`, 2 saham. */
function group(asset, price, n, wins, startMs = now - DAY) {
  return Array.from({ length: n }, (_, i) => {
    const won = i < wins;
    const cost = 2 * price;
    return { asset, price, qty: 2, cost, won, pnl: (won ? 2 : 0) - cost, endMs: startMs + i * 60_000 };
  });
}

test('groupStats + smartScale: hanya kelompok yang terbukti untung yang dinaikkan', () => {
  const trades = [...group('BTC', 0.89, 40, 40), ...group('CC', 0.78, 40, 33), ...group('ETH', 0.8, 10, 10)];
  const st = groupStats(trades);
  const btc = st.get('BTC 0.85+');
  assert.equal(btc.n, 40);
  assert.ok(Math.abs(btc.roi - (2 - 1.78) / 1.78) < 1e-9);
  assert.equal(smartScale(btc, { minN: 30, fullRoi: 0.08 }).scale, 1); // semua menang: ROI aman 12% >= 8%
  const cc = smartScale(st.get('CC 0.70-0.85'), { minN: 30, fullRoi: 0.08 });
  assert.equal(cc.scale, 0); // untung tipis & bervariasi: belum terbukti
  assert.match(cc.reason, /belum terbukti/);
  const eth = smartScale(st.get('ETH 0.70-0.85'), { minN: 30 });
  assert.deepEqual([eth.scale, eth.reason], [0, 'data 10/30 posisi']);
  assert.equal(smartUsd(2, 6, 0.5), 4);
  assert.equal(smartUsd(2, 6, 1.5), 6);
  // Simulasi: BTC 40 posisi x 4 saham tambahan (6/0.89 → 6 saham) + CC & ETH tetap
  const sim = simulateSmart(trades, st, { base: 2, max: 6, minN: 30, fullRoi: 0.08 });
  const base = trades.reduce((a, t) => a + t.pnl, 0);
  assert.ok(Math.abs(sim - (base + 40 * 0.11 * 4)) < 1e-6); // 6 saham, untung 0.11 per saham
  const txt = formatSmart(trades, { base: 2, max: 6, nowMs: now });
  assert.match(txt, /BTC 0\.85\+\s+40 posisi · ROI +\+12\.4% · aman +\+12\.4% → skala 100% · taruhan \$6\.00/);
  assert.match(txt, /CC 0\.70-0\.85 .* taruhan biasa \(\$2\): belum terbukti/);
  assert.match(txt, /PERHATIAN: perkiraan ini OPTIMIS/);
});

test('OpenerSmart: gabungan semua akun, dibaca bertahap tanpa dobel', () => {
  const mk = (name) => fs.mkdtempSync(path.join(os.tmpdir(), `unh-smart-${name}-`));
  const settle = (id, asset, price, won, endMs) => ({ kind: 'settle', v: 3, live: true, ts: new Date(endMs + 30_000).toISOString(), marketId: id, asset, endMs, outcomeUp: won ? 1 : 0, paper: { side: 'up', quantity: 2, price, fee: 0, strategy: 'opener' } });
  const write = (dir, rows, append = false) => fs[append ? 'appendFileSync' : 'writeFileSync'](path.join(dir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  const d1 = mk('a1');
  const d2 = mk('a2');
  const t0 = Date.now() - DAY;
  write(d1, Array.from({ length: 20 }, (_, i) => settle(`A${i}`, 'BTC', 0.9, true, t0 + i * 1000)).concat([settle('OLD', 'BTC', 0.9, false, Date.now() - 9 * DAY)]));
  write(d2, Array.from({ length: 15 }, (_, i) => settle(`A${i}`, 'BTC', 0.9, true, t0 + i * 1000)));
  const s = new OpenerSmart({ accounts: [{ name: 'Akun1', logDir: d1 }, { name: 'Akun2', logDir: d2 }], minN: 30, fullRoi: 0.08 }).refresh();
  assert.equal(s.count, 35); // posisi lama (> 7 hari) tidak dihitung
  assert.equal(s.verdict('BTC', 0.91).scale, 1);
  assert.equal(s.verdict('BTC', 0.8).scale, 0); // kelompok harga lain: belum ada data
  assert.deepEqual(s.proven().map((g) => g.key), ['BTC 0.85+']);
  // Baris baru (termasuk satu catatan yang sama dicatat ulang) dibaca tanpa menghitung dobel
  write(d2, [settle('A0', 'BTC', 0.9, true, t0), settle('B1', 'BTC', 0.9, false, t0 + 99_000)], true);
  s.refresh();
  assert.equal(s.count, 36);
  assert.equal(s.stats.get('BTC 0.85+').wins, 35);
});

async function setup() {
  const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
  const m = structuredClone(fx);
  m.id = 'MKT1';
  const endMs = Date.now() + 120_000;
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  m.orderBookStats = { bestAskByOutcome: { Up: '0.80' }, effectiveBestAskByOutcome: {} };
  const orders = [];
  const api = {
    feed: async () => ({ items: [{ type: 'market', market: m }] }),
    market: async () => ({ market: m }),
    placeOrder: async (o) => {
      orders.push(o);
      return { order: { id: String(orders.length), status: 'Placed' } };
    },
    openOrders: async () => [],
    cancelOrders: async () => ({}),
    trades: async () => [],
  };
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-smart-bot-'));
  const cfg = { ...loadConfig(), dryRun: false, strategy: 'sniper', assets: ['BTC'], logDir, openerEnabled: true, openerUsd: 2, openerMinProb: 0.85, openerMinEdge: 0.06, openerMinPrice: 0.5, openerMaxPrice: 0.92, openerMaxSec: 240, openerPollMs: 0, openerMaxAttempts: 2, openerSmartMaxUsd: 8, maxOpenExposureUsd: 200, telegramNotifyShots: false };
  const journal = [];
  const bot = new Bot({ cfg, api, prices: { setAssetSource() {}, series: async () => null, twap: async () => null }, log: { info() {}, warn() {}, error() {}, debug() {}, journal: (r) => journal.push(r) } });
  bot.account.available = 1000;
  bot.lastRisk = Date.now();
  bot.computeProbability = async (entry) => {
    entry.strike = { value: 68714.62, final: true, source: 'tes' };
    return { pUp: 0.95, zUp: 1.6, spot: 68800, sigma: 0.001, dataOk: true, knownCount: 30, elapsed: 30 };
  };
  await bot.refreshMarkets();
  return { bot, orders, journal };
}

test('handleOpener: tanpa pembuka pintar taruhan biasa; dengan kelompok terbukti taruhan dinaikkan', async () => {
  const plain = await setup();
  await plain.bot.tick();
  assert.equal(plain.orders.length, 1);
  assert.equal(plain.orders[0].quantity, 2); // $2 @ 0.80

  const smart = await setup();
  smart.bot.openerSmart = { verdict: () => ({ key: 'BTC 0.70-0.85', scale: 1, stats: { n: 40, roi: 0.104 }, reason: 'terbukti' }) };
  await smart.bot.tick();
  assert.equal(smart.orders.length, 1);
  assert.ok(smart.orders[0].quantity >= 9 && smart.orders[0].quantity <= 10, `jumlah ${smart.orders[0].quantity}`); // $8 @ 0.80
  const rec = smart.journal.find((r) => r.kind === 'order');
  assert.deepEqual(rec.smart, { group: 'BTC 0.70-0.85', scale: 1, n: 40, roi: 0.104, reason: 'terbukti' });

  const weak = await setup();
  weak.bot.openerSmart = { verdict: () => ({ key: 'BTC 0.70-0.85', scale: 0, stats: null, reason: 'data 5/30 posisi' }) };
  await weak.bot.tick();
  assert.equal(weak.orders[0].quantity, 2); // belum terbukti: tetap taruhan biasa
});
