// Mode pembeli akhir (LATE_ENABLED): di jendela sniper, bila sniper tidak membeli, beli kecil hanya
// di kelompok yang terbukti untung (edge >= 6¢, harga <= 0.92, aset & durasi terpilih).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';
import { Learner } from '../src/analytics.js';
import { SummaryWatcher, formatResults } from '../src/summary.js';
import { RECORD_VERSION } from '../src/analytics.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const silent = { info() {}, warn() {}, error() {}, debug() {} };
const LATE = {
  openerEnabled: false,
  lateEnabled: true,
  lateUsd: 2,
  lateMinProb: 0.85,
  lateMinEdge: 0.06,
  lateMinPrice: 0.5,
  lateMaxPrice: 0.92,
  lateMaxSec: 45,
  lateMinSec: 5,
  lateAssets: ['BTC', 'CC'],
  lateMaxDurationSec: 900,
  lateProbMode: 'min',
  lateMaxAttempts: 2,
  lateMaxDailyLossUsd: 6,
  lateLearnTrades: 20,
  lateAddSnipe: true,
  lateNotify: false,
  snipeProbeEveryRound: false,
};

async function setup({ leftSec = 30, ask = '0.80', pUp = 0.93, cfgExtra = {} } = {}) {
  const m = structuredClone(fx);
  m.id = 'MKT1';
  const setLeft = (sec) => {
    const endMs = Date.now() + sec * 1000;
    m.endTime = new Date(endMs).toISOString();
    m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
    return endMs;
  };
  setLeft(leftSec);
  m.orderBookStats = { bestAskByOutcome: { Up: ask }, effectiveBestAskByOutcome: {} };
  const orders = [];
  const state = { open: [], fills: [], pUp, zUp: 1.5 };
  const api = {
    feed: async () => ({ items: [{ type: 'market', market: m }] }),
    market: async () => ({ market: m }),
    placeOrder: async (o) => {
      orders.push(o);
      return { order: { id: String(orders.length), status: 'Placed' } };
    },
    openOrders: async () => state.open,
    cancelOrders: async () => ({}),
    trades: async () => state.fills,
  };
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-late-'));
  const cfg = { ...loadConfig(), ...LATE, dryRun: false, strategy: 'sniper', assets: ['BTC'], logDir, maxOpenExposureUsd: 200, snipeUsd: 30, snipeMaxUsd: 50, snipeLockedUsd: 50, snipeMinPrice: 0.93, telegramNotifyShots: false, ...cfgExtra };
  const journal = [];
  const bot = new Bot({ cfg, api, prices: { setAssetSource() {}, series: async () => null, twap: async () => null }, log: { ...silent, journal: (r) => journal.push(r) } });
  bot.account.available = 1000;
  bot.lastRisk = Date.now();
  bot.computeProbability = async (entry) => {
    entry.strike = { value: 68714.62, final: true, source: 'tes' };
    return { pUp: state.pUp, zUp: state.zUp, spot: 68800, sigma: 0.001, dataOk: true, knownCount: 30, elapsed: 30 };
  };
  await bot.refreshMarkets();
  const entry = bot.markets.get('MKT1');
  return { bot, entry, orders, state, m, journal, setLeft };
}

test('pembeli akhir: default mati; bila aktif membeli $2 di jendela sniper saat sniper tidak membeli', async () => {
  const off = await setup({ cfgExtra: { lateEnabled: false } });
  await off.bot.tick();
  assert.equal(off.orders.length, 0);

  const { bot, entry, orders, journal } = await setup();
  await bot.tick();
  assert.equal(orders.length, 1);
  assert.deepEqual([orders[0].price, orders[0].quantity, orders[0].outcome], ['0.80', 2, 'out_0']);
  assert.equal(journal.find((r) => r.kind === 'order').strategy, 'late');
  assert.equal(entry.opener.late, true);
  assert.deepEqual(entry.opener.orderIds, ['1']);
  // Alasan sniper tetap terlihat, keputusan mode akhir ditambahkan di belakangnya
  assert.match(entry.lastDecision, /sniper.* · akhir: BELI UP @ 0\.80/);
  await bot.tick();
  await bot.tick();
  assert.equal(orders.length, 1); // satu posisi per market
});

test('pembeli akhir: hanya di kelompok yang terbukti untung (waktu, aset, durasi, untung, harga)', async () => {
  const cases = [
    [{ leftSec: 60 }, null], // di luar jendela sniper
    [{ leftSec: 4.6 }, null], // di bawah LATE_MIN_SEC
    [{ cfgExtra: { lateAssets: ['CC'] } }, null], // BTC tidak dipilih
    [{ cfgExtra: { lateMaxDurationSec: 200 } }, null], // market 5 menit lebih panjang dari batas
    [{ ask: '0.88' }, /akhir: untung tipis/], // edge ~4.5¢ < 6¢
    [{ ask: '0.93', pUp: 0.96 }, /akhir: ask 0\.93 > maks 0\.92/], // 0.93-0.97 = impas di data bot lama
    [{ pUp: 0.84 }, /akhir: arah belum cukup jelas/],
  ];
  for (const [opts, reason] of cases) {
    const s = await setup(opts);
    await s.bot.tick();
    assert.equal(s.orders.length, 0, JSON.stringify(opts));
    if (reason) assert.match(s.entry.lastDecision, reason);
  }
});

test('pembeli akhir: rem rugi harian & pembelajaran terpisah dari pembuka', async () => {
  // Rugi pembuka tidak menghentikan mode akhir
  const a = await setup();
  a.bot.recentTrades.push({ ts: new Date().toISOString(), pnl: -9, won: false, strategy: 'opener' });
  await a.bot.tick();
  assert.equal(a.orders.length, 1);

  // Rugi mode akhir >= LATE_MAX_DAILY_LOSS_USD: berhenti, satu peringatan Telegram
  const b = await setup({ cfgExtra: { telegramNotifyShots: true } });
  const msgs = [];
  b.bot.tg = { send: (m) => msgs.push(m) };
  b.bot.recentTrades.push({ ts: new Date().toISOString(), pnl: -6.5, won: false, strategy: 'late' });
  await b.bot.tick();
  await b.bot.tick();
  assert.equal(b.orders.length, 0);
  assert.match(b.entry.lastDecision, /akhir: rem: rugi pembeli akhir/);
  assert.equal(msgs.filter((m) => /Rem pembeli akhir aktif/.test(m)).length, 1);

  // Rentang harga yang terbukti rugi untuk mode akhir diblokir; data pembuka tidak dipakai
  const L = new Learner();
  const now = Date.now();
  for (let i = 0; i < 20; i++) L.trades.push({ strategy: 'late', price: 0.8, pnl: i % 2 ? 0.38 : -1.62, won: !!(i % 2), ts: new Date(now - i * 60_000).toISOString() });
  assert.equal(L.openerVerdict(0.8, 20, now, 'late').blocked, true);
  assert.equal(L.openerVerdict(0.8, 20, now).blocked, false); // pembuka tidak terpengaruh
  const c = await setup();
  c.bot.learner.trades.push(...L.trades);
  await c.bot.tick();
  assert.equal(c.orders.length, 0);
  assert.match(c.entry.lastDecision, /akhir: dilewati, harga 0\.70-0\.85 terbukti rugi/);
});

test('pembeli akhir terisi -> sniper boleh menambah saat pasti; rekonsiliasi mencatat late/sniper', async () => {
  const { bot, entry, orders, state, m } = await setup();
  await bot.tick();
  assert.equal(orders.length, 1);
  await bot.tick(); // order sudah tidak terbuka = terisi
  assert.equal(entry.hasPosition, true);

  m.orderBookStats = { bestAskByOutcome: { Up: '0.96' }, effectiveBestAskByOutcome: {} };
  state.pUp = 0.999;
  state.zUp = 6;
  entry.zHist = [6, 5, 4, 3, 2, 1].map((s) => ({ at: Date.now() - s * 1000, z: 6 }));
  await bot.tick();
  assert.equal(orders.length, 2);
  assert.equal(orders[1].price, '0.96');

  state.fills = [{ order_id: '1', side: 'bid', qty: 2, payment: -1.6, fee: 0.016 }];
  await bot.reconcileFills(entry);
  assert.deepEqual([entry.paper.strategy, entry.paper.firstBuy], ['late', 'late']);
  state.fills.push({ order_id: '2', side: 'bid', qty: 50, payment: -48, fee: 0.096 });
  await bot.reconcileFills(entry);
  assert.deepEqual([entry.paper.strategy, entry.paper.quantity, entry.paper.openerQty, entry.paper.firstBuy], ['sniper', 52, 2, 'late']);

  // LATE_ADD_SNIPE=false: posisi akhir tidak ditambah
  const b = await setup({ cfgExtra: { lateAddSnipe: false } });
  await b.bot.tick();
  await b.bot.tick();
  b.m.orderBookStats = { bestAskByOutcome: { Up: '0.96' }, effectiveBestAskByOutcome: {} };
  b.state.pUp = 0.999;
  b.state.zUp = 6;
  b.entry.zHist = [6, 5, 4, 3, 2, 1].map((s) => ({ at: Date.now() - s * 1000, z: 6 }));
  await b.bot.tick();
  assert.equal(b.orders.length, 1);
});

test('pembeli akhir: Telegram ⏱️ AKHIR, PnL hari ini memisahkan akhir & menghitungnya di total bot', async () => {
  const s = await setup({ cfgExtra: { telegramNotifyShots: true, lateNotify: true, accountName: 'Akun1' } });
  const msgs = [];
  s.bot.tg = { send: (m) => msgs.push(m) };
  await s.bot.tick();
  assert.match(msgs[0], /⏱️ <b>AKHIR BTC.* UP<\/b>/s);
  assert.match(msgs[0], /2 kontrak @ 0\.80/);

  const now = new Date().toISOString();
  s.bot.recentTrades.push({ ts: now, pnl: 0.38, won: true, strategy: 'late' }, { ts: now, pnl: 1.9, won: true, strategy: 'sniper' });
  const t = s.bot.todayStats();
  assert.deepEqual([t.botTrades, Math.round(t.botPnl * 100), Math.round(t.latePnl * 100), t.openerPnl], [2, 228, 38, 0]);
  await s.bot.notifyResult(s.entry, { side: 'up', won: true, pnl: 0.38, quantity: 2, price: 0.8, strategy: 'late' }, 1, 'unhedged');
  const res = msgs.at(-1);
  assert.match(res, /BTC UP · akhir/);
  assert.match(res, /2 posisi, akhir \+\$0\.38\)/);

  // LATE_NOTIFY=false: pembelian akhir tidak dikirim ke Telegram
  const q = await setup({ cfgExtra: { telegramNotifyShots: true, lateNotify: false } });
  const qm = [];
  q.bot.tg = { send: (m) => qm.push(m) };
  await q.bot.tick();
  assert.equal(q.orders.length, 1);
  assert.equal(qm.filter((m) => /AKHIR/.test(m)).length, 0);
});

test('ringkasan gabungan & hasil: posisi akhir ditandai ⏱️, strategi "akhir"', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-sum-late-'));
  const logDir = path.join(dir, 'logs');
  fs.mkdirSync(logDir);
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), '');
  const sent = [];
  const w = new SummaryWatcher({ accounts: [{ name: 'Akun1', logDir }], notifier: { send: (m) => sent.push(m) }, waitMs: 0 });
  fs.writeFileSync(path.join(logDir, 'status.json'), JSON.stringify({ balance: 100, today: { botPnl: 0.38, botTrades: 1, botWins: 1 }, total: { pnl: 0.38, w: 1, n: 1 } }));
  const rec = (marketId, paper) => ({ kind: 'settle', v: RECORD_VERSION, live: true, ts: new Date().toISOString(), marketId, asset: 'CC', endMs: Date.now(), durationSec: 300, outcomeUp: 1, paper });
  fs.appendFileSync(
    path.join(logDir, 'decisions.jsonl'),
    [
      rec('X', { side: 'up', price: 0.8, quantity: 2, fee: 0.02, strategy: 'late' }),
      rec('Y', { side: 'up', price: 0.95, quantity: 40, fee: 0.1, strategy: 'sniper', openerQty: 2, firstBuy: 'late' }),
    ]
      .map((r) => JSON.stringify(r))
      .join('\n') + '\n',
  );
  w.poll();
  assert.equal(sent.length, 1);
  assert.match(sent[0], /CC UP ⏱️ · 2 @ 0\.80/);
  assert.match(sent[0], /CC UP ⏱️\+🎯 · 40 @ 0\.95/);
  assert.match(sent[0], /⏱️ = pembeli akhir \$2/);
  assert.doesNotMatch(sent[0], /🟦/);

  const text = formatResults([{ name: 'Akun1', by: { late: { n: 2, wins: 2, pnl: 0.5 } }, sent: { late: 3 } }], 24);
  assert.match(text, /akhir 2\/2 menang \+\$0\.50/);
  assert.match(text, /3 round \(akhir\)/);
});

test('config: LATE_* divalidasi dan jendela akhir dijepit ke jendela sniper', () => {
  const keys = ['LATE_ENABLED', 'LATE_MAX_SEC', 'LATE_MIN_SEC', 'LATE_MAX_PRICE', 'LATE_ASSETS', 'ENV_FILE'];
  const saved = Object.fromEntries(keys.map((k) => [k, process.env[k]]));
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-late-cfg-'));
  fs.writeFileSync(path.join(dir, '.env'), '');
  try {
    process.env.ENV_FILE = path.join(dir, '.env');
    process.env.LATE_ENABLED = 'true';
    process.env.LATE_MAX_SEC = '90';
    process.env.LATE_MIN_SEC = '1';
    const c = loadConfig();
    assert.deepEqual([c.lateEnabled, c.lateMaxSec, c.lateMinSec, c.lateAssets, c.lateMaxPrice, c.lateMinEdge], [true, c.snipeMaxSec, c.snipeMinSec, ['BTC', 'CC'], 0.92, 0.06]);
    process.env.LATE_MAX_PRICE = '0.99';
    assert.throws(() => loadConfig(), /LATE_MAX_PRICE/);
    delete process.env.LATE_ENABLED;
    assert.equal(loadConfig().lateEnabled, false); // tanpa LATE_ENABLED tidak divalidasi & tetap mati
  } finally {
    for (const k of keys) {
      if (saved[k] === undefined) delete process.env[k];
      else process.env[k] = saved[k];
    }
  }
});
