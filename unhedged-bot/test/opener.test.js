// Mode pembuka (OPENER_ENABLED): beli kecil lebih awal, sniper boleh menambah bila arah sama sudah pasti.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';
import { decideOpener } from '../src/strategy.js';
import { Learner } from '../src/analytics.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const silent = { info() {}, warn() {}, error() {}, debug() {} };
const OPEN = { openerEnabled: true, openerUsd: 2, openerMinProb: 0.85, openerMinEdge: 0.06, openerMinPrice: 0.5, openerMaxPrice: 0.92, openerMaxSec: 240, openerPollMs: 0, openerMaxAttempts: 2, openerMaxDailyLossUsd: 6, openerLearnTrades: 20, openerAddSnipe: true, openerNotify: false };

async function setup({ leftSec = 120, ask = '0.80', pUp = 0.93, cfgExtra = {} } = {}) {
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
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-open-'));
  const cfg = { ...loadConfig(), ...OPEN, dryRun: false, strategy: 'sniper', assets: ['BTC'], logDir, maxOpenExposureUsd: 200, snipeUsd: 30, snipeMaxUsd: 50, snipeLockedUsd: 50, snipeMinPrice: 0.93, telegramNotifyShots: false, ...cfgExtra };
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

test('decideOpener: syarat peluang, harga, dan untung setelah fee', () => {
  const book = (a) => ({ up: { bestAsk: a }, down: { bestAsk: null } });
  const base = { side: 'up', feeRate: 0.05, cfg: { ...OPEN, feeModel: 'official' }, exposureLeftUsd: 100 };
  const buy = decideOpener({ ...base, prob: 0.93, book: book(0.8) });
  assert.deepEqual([buy.action, buy.strategy, buy.quantity, buy.price], ['buy', 'opener', 2, 0.8]);
  assert.equal(decideOpener({ ...base, prob: 0.8, book: book(0.6) }).code, 'unsure');
  assert.equal(decideOpener({ ...base, prob: 0.9, book: book(0.86) }).code, 'thin_ev');
  assert.equal(decideOpener({ ...base, prob: 0.99, book: book(0.95) }).code, 'too_pricey');
  assert.equal(decideOpener({ ...base, prob: 0.99, book: book(null) }).code, 'no_ask');
});

test('pembuka: beli $2 lebih awal bila model melihat untung; default (mati) tidak membeli', async () => {
  const off = await setup({ cfgExtra: { openerEnabled: false } });
  await off.bot.tick();
  assert.equal(off.orders.length, 0);

  const { bot, entry, orders, journal } = await setup();
  await bot.tick();
  assert.equal(orders.length, 1);
  assert.deepEqual([orders[0].price, orders[0].quantity, orders[0].outcome], ['0.80', 2, 'out_0']);
  assert.equal(journal.find((r) => r.kind === 'order').strategy, 'opener');
  assert.deepEqual(entry.opener.orderIds, ['1']);
});

test('pembuka terisi -> sniper menambah besar saat arah sama sudah pasti; arah berlawanan tidak ditambah', async () => {
  const { bot, entry, orders, state, m, setLeft } = await setup();
  await bot.tick();
  assert.equal(orders.length, 1);
  await bot.tick(); // order sudah tidak terbuka = terisi
  assert.equal(entry.hasPosition, true);
  await bot.tick();
  assert.equal(orders.length, 1); // masih di luar jendela sniper: hanya menahan

  // Masuk jendela sniper, arah UP sudah pasti, penjual 0.96
  entry.window.endMs = setLeft(30);
  m.orderBookStats = { bestAskByOutcome: { Up: '0.96' }, effectiveBestAskByOutcome: {} };
  state.pUp = 0.999;
  state.zUp = 6;
  entry.zHist = [6, 5, 4, 3, 2, 1].map((s) => ({ at: Date.now() - s * 1000, z: 6 }));
  await bot.tick();
  assert.equal(orders.length, 2);
  assert.equal(orders[1].price, '0.96');
  assert.ok(orders[1].quantity >= 30);
  await bot.tick();
  await bot.tick();
  assert.equal(orders.length, 2); // hanya satu kali tambah

  // Rekonsiliasi: hanya pembuka yang terisi -> tetap dicatat 'opener'
  state.fills = [{ order_id: '1', side: 'bid', qty: 2, payment: -1.6, fee: 0.016 }];
  await bot.reconcileFills(entry);
  assert.deepEqual([entry.paper.strategy, entry.paper.quantity], ['opener', 2]);
  state.fills.push({ order_id: '2', side: 'bid', qty: 50, payment: -48, fee: 0.096 });
  await bot.reconcileFills(entry);
  assert.deepEqual([entry.paper.strategy, entry.paper.quantity, entry.paper.openerQty], ['sniper', 52, 2]);

  const b = await setup();
  await b.bot.tick();
  await b.bot.tick();
  b.entry.window.endMs = b.setLeft(30);
  b.m.orderBookStats = { bestAskByOutcome: { Down: '0.96' }, effectiveBestAskByOutcome: {} };
  b.state.pUp = 0.001;
  b.state.zUp = -6;
  b.entry.zHist = [6, 5, 4, 3, 2, 1].map((s) => ({ at: Date.now() - s * 1000, z: -6 }));
  await b.bot.tick();
  assert.equal(b.orders.length, 1);
  assert.match(b.entry.lastDecision, /berlawanan/);
});

test('pembuka belajar: rentang harga yang terbukti rugi diblokir; rem rugi harian', async () => {
  const L = new Learner();
  const now = Date.now();
  for (let i = 0; i < 20; i++) L.trades.push({ strategy: 'opener', price: 0.8, pnl: i % 2 ? 0.38 : -1.62, won: !!(i % 2), ts: new Date(now - i * 60_000).toISOString() });
  assert.equal(L.openerVerdict(0.8, 20).blocked, true);
  assert.equal(L.openerVerdict(0.6, 20).blocked, false); // rentang lain tidak terpengaruh
  assert.equal(L.openerVerdict(0.8, 20, now + 8 * 86400_000).blocked, false); // data lama kedaluwarsa

  // Belajar per aset x arah: hanya CC DOWN yang rugi; CC UP & BTC DOWN untung -> tidak diblokir
  const S = new Learner();
  const ago = (i) => new Date(now - i * 60_000).toISOString();
  for (let i = 0; i < 20; i++) S.trades.push({ strategy: 'opener', asset: 'CC', side: 'down', price: 0.8, pnl: i % 2 ? 0.38 : -1.62, won: !!(i % 2), ts: ago(i) });
  for (let i = 0; i < 40; i++) S.trades.push({ strategy: 'opener', asset: 'CC', side: 'up', price: 0.8, pnl: 0.38, won: true, ts: ago(i) });
  for (let i = 0; i < 25; i++) S.trades.push({ strategy: 'opener', asset: 'BTC', side: 'down', price: 0.8, pnl: 0.38, won: true, ts: ago(i) });
  assert.equal(S.openerVerdict(0.8, 20).blocked, false); // rentang harga gabungan untung
  const dn = S.openerSideVerdict('CC', 'down', 20, now);
  assert.equal(dn.blocked, true);
  assert.equal(dn.bucket, 'CC DOWN');
  assert.equal(dn.n, 20);
  assert.match(dn.reason, /beli CC DOWN terbukti rugi \(10\/20 menang, \$-12\.40 dalam 7 hari\)/);
  assert.equal(S.openerSideVerdict('CC', 'up', 20, now).blocked, false);
  assert.equal(S.openerSideVerdict('BTC', 'down', 20, now).blocked, false);
  assert.equal(S.openerSideVerdict('ETH', 'down', 20, now).blocked, false); // tanpa data
  assert.equal(S.openerSideVerdict('CC', 'down', 20, now + 8 * 86400_000).blocked, false); // kedaluwarsa

  const a = await setup();
  a.bot.learner.trades.push(...L.trades);
  await a.bot.tick();
  assert.equal(a.orders.length, 0);
  assert.match(a.entry.lastDecision, /terbukti rugi/);

  // OPENER_LEARN_BY_SIDE: BTC UP terbukti rugi (rentang harga gabungan untung) -> dilewati hanya bila saklar menyala
  const losing = [];
  for (let i = 0; i < 20; i++) losing.push({ strategy: 'opener', asset: 'BTC', side: 'up', price: 0.6, pnl: i % 2 ? 0.38 : -1.62, won: !!(i % 2), ts: new Date(now - i * 60_000).toISOString() });
  const offSide = await setup();
  offSide.bot.learner.trades.push(...losing);
  await offSide.bot.tick();
  assert.equal(offSide.orders.length, 1);
  const onSide = await setup({ cfgExtra: { openerLearnBySide: true } });
  onSide.bot.learner.trades.push(...losing);
  await onSide.bot.tick();
  assert.equal(onSide.orders.length, 0);
  assert.match(onSide.entry.lastDecision, /beli BTC UP terbukti rugi/);

  const b = await setup();
  b.bot.recentTrades.push({ ts: Date.now(), pnl: -6.5, won: false, strategy: 'opener' });
  await b.bot.tick();
  assert.equal(b.orders.length, 0);
  assert.match(b.entry.lastDecision, /rem: rugi pembuka/);
});

test('OPENER_PROB_MODE=cal memakai peluang terkalibrasi; default min memakai yang paling hati-hati', async () => {
  // Model mentah 0.84 (di bawah syarat 0.85), kalibrasi dari hasil nyata menaikkannya ke 0.92
  const run = async (mode) => {
    const s = await setup({ pUp: 0.84, cfgExtra: { openerProbMode: mode } });
    s.bot.learner.calibrate = (p) => (p === 0.84 ? 0.92 : p);
    await s.bot.tick();
    return s;
  };
  const strict = await run('min');
  assert.equal(strict.orders.length, 0);
  assert.match(strict.entry.lastDecision, /belum cukup jelas/);
  const cal = await run('cal');
  assert.equal(cal.orders.length, 1);
  assert.equal(cal.orders[0].price, '0.80');
});

test('Telegram: pembelian pembuka dikirim (🟦 PEMBUKA), PnL hari ini & total ikut menghitung pembuka', async () => {
  const s = await setup({ cfgExtra: { telegramNotifyShots: true, openerNotify: true, accountName: 'Akun4' } });
  const msgs = [];
  s.bot.tg = { send: (m) => msgs.push(m) };
  await s.bot.tick();
  assert.equal(s.orders.length, 1);
  assert.match(msgs[0], /\[Akun4\].*🟦 <b>PEMBUKA BTC.* UP<\/b>/s);
  assert.match(msgs[0], /2 kontrak @ 0\.80/);

  // Hasil: pembuka menang -> hari ini & total memakai semua posisi bot
  const now = new Date().toISOString();
  s.bot.recentTrades.push({ ts: now, pnl: 0.38, won: true, strategy: 'opener' }, { ts: now, pnl: 1.9, won: true, strategy: 'sniper' });
  s.bot.stratStats.opener = { trades: 1, wins: 1, pnl: 0.38, cost: 1.62 };
  s.bot.stratStats.sniper = { trades: 1, wins: 1, pnl: 1.9, cost: 48 };
  const t = s.bot.todayStats();
  assert.deepEqual([t.botTrades, Math.round(t.botPnl * 100)], [2, 228]);
  assert.deepEqual(s.bot.botTotals(), { pnl: 2.28, n: 2, w: 2 });
  s.bot.writeStatus();
  const st = JSON.parse(fs.readFileSync(path.join(s.bot.cfg.logDir, 'status.json'), 'utf8'));
  assert.equal(st.today.botTrades, 2);
  assert.equal(st.total.n, 2);

  // Rem pembuka: satu peringatan Telegram, lalu diam
  s.bot.recentTrades.push({ ts: now, pnl: -7, won: false, strategy: 'opener' });
  s.entry.order = null;
  s.entry.openerAttempts = 0;
  await s.bot.handleOpener(s.entry, 120, { pUp: 0.93, dataOk: true }, 0.93, '[t]', '', 100);
  await s.bot.handleOpener(s.entry, 110, { pUp: 0.93, dataOk: true }, 0.93, '[t]', '', 100);
  assert.equal(msgs.filter((m) => /Rem pembuka aktif/.test(m)).length, 1);
});

test('bayangan pembuka sampai detik akhir: balik arah & beli detik akhir dicatat sekali, tidak ada order', async () => {
  // Memegang UP dari pembuka, di sisa 30 dtk arah berbalik ke DOWN dan penjual DOWN 0.80 -> catatan 'opener-flip'
  const { bot, entry, orders, state, m, setLeft, journal } = await setup();
  await bot.tick();
  await bot.tick(); // terisi
  assert.equal(entry.hasPosition, true);
  entry.window.endMs = setLeft(30);
  m.orderBookStats = { bestAskByOutcome: { Down: '0.80' }, effectiveBestAskByOutcome: {} };
  state.pUp = 0.05;
  state.zUp = -2;
  await bot.tick();
  await bot.tick();
  assert.equal(orders.length, 1); // hanya pembelian pembuka awal
  const flips = journal.filter((r) => r.kind === 'shadow' && r.strategy === 'opener-flip');
  assert.equal(flips.length, 1);
  assert.deepEqual([flips[0].side, flips[0].price, flips[0].held.side, flips[0].held.quantity, flips[0].suspicious], ['down', 0.8, 'up', 2, false]);
  assert.ok(flips[0].quantity >= 1);

  // Arah tetap sama -> tidak ada catatan balik arah
  const same = await setup();
  await same.bot.tick();
  await same.bot.tick();
  same.entry.window.endMs = same.setLeft(30);
  same.m.orderBookStats = { bestAskByOutcome: { Up: '0.80', Down: '0.30' }, effectiveBestAskByOutcome: {} };
  await same.bot.tick();
  assert.equal(same.journal.filter((r) => r.kind === 'shadow' && r.strategy?.startsWith('opener-')).length, 0);

  // Belum ada posisi, sisa 30 dtk, sniper mode pantau: pembuka detik akhir dicatat, tidak dibeli
  const end = await setup({ leftSec: 30, ask: '0.85', pUp: 0.95, cfgExtra: { snipeEnabled: false } });
  await end.bot.tick();
  await end.bot.tick();
  assert.equal(end.orders.length, 0);
  const ends = end.journal.filter((r) => r.kind === 'shadow' && r.strategy === 'opener-end');
  assert.equal(ends.length, 1);
  assert.deepEqual([ends[0].side, ends[0].price, ends[0].held], ['up', 0.85, undefined]);

  // Mode pembeli akhir asli menyala -> tidak dicatat sebagai bayangan (yang asli yang membeli)
  const late = await setup({ leftSec: 30, ask: '0.85', pUp: 0.95, cfgExtra: { snipeEnabled: false, lateEnabled: true, lateAssets: ['BTC'] } });
  await late.bot.tick();
  assert.equal(late.journal.filter((r) => r.kind === 'shadow' && r.strategy === 'opener-end').length, 0);
  assert.equal(late.orders.length, 1);

  // Di luar jendela detik akhir / aset tidak termasuk OPENER_ASSETS -> tidak dicatat
  const early = await setup({ leftSec: 120, ask: '0.85', pUp: 0.95, cfgExtra: { snipeEnabled: false } });
  await early.bot.tick();
  assert.equal(early.journal.filter((r) => r.kind === 'shadow').length, 0);
  const other = await setup({ leftSec: 30, ask: '0.85', pUp: 0.95, cfgExtra: { snipeEnabled: false, openerAssets: ['ETH'] } });
  await other.bot.tick();
  assert.equal(other.journal.filter((r) => r.kind === 'shadow' && r.strategy === 'opener-end').length, 0);
});

test('bayangan berbalik murah: model yakin, pasar menjual murah -> dicatat sekali + cek penjual masih ada; tidak ada order', async () => {
  // Model UP 85%, pasar menjual UP 0.16 di sisa 35 dtk (seperti contoh CC 5 menit)
  const a = await setup({ leftSec: 35, ask: '0.16', pUp: 0.85, cfgExtra: { snipeEnabled: false } });
  await a.bot.tick();
  assert.equal(a.journal.filter((r) => r.kind === 'shadow' && r.strategy === 'cheap').length, 0); // menunggu cek ulang
  await a.bot.tick();
  await a.bot.tick();
  const rec = a.journal.filter((r) => r.kind === 'shadow' && r.strategy === 'cheap');
  assert.equal(rec.length, 1);
  assert.deepEqual([rec[0].side, rec[0].price, rec[0].quantity, rec[0].stillThere, rec[0].heldSide], ['up', 0.16, 11, true, null]);
  assert.ok(Number.isFinite(rec[0].recheckMs));
  assert.equal(a.orders.length, 0);

  // Penjual murah hilang sebelum dicek lagi -> stillThere false
  const b = await setup({ leftSec: 35, ask: '0.16', pUp: 0.85, cfgExtra: { snipeEnabled: false } });
  await b.bot.tick();
  b.m.orderBookStats = { bestAskByOutcome: { Up: '0.45' }, effectiveBestAskByOutcome: {} };
  await b.bot.tick();
  assert.equal(b.journal.find((r) => r.kind === 'shadow' && r.strategy === 'cheap').stillThere, false);

  // Tidak cukup yakin / harga tidak murah / untung tipis / di luar 60 dtk terakhir -> tidak dicatat
  for (const o of [{ pUp: 0.55, ask: '0.16' }, { pUp: 0.95, ask: '0.60' }, { pUp: 0.6, ask: '0.495' }, { pUp: 0.85, ask: '0.16', leftSec: 120 }]) {
    const x = await setup({ leftSec: 35, ...o, cfgExtra: { snipeEnabled: false } });
    await x.bot.tick();
    await x.bot.tick();
    assert.equal(x.journal.filter((r) => r.kind === 'shadow' && r.strategy === 'cheap').length, 0, JSON.stringify(o));
  }

  // Belum sempat dicek ulang saat market selesai -> ditulis sebelum catatan settle (stillThere null)
  const c = await setup({ leftSec: 35, ask: '0.16', pUp: 0.85, cfgExtra: { snipeEnabled: false } });
  await c.bot.tick();
  c.m.winningOutcome = c.entry.sides.up.index;
  c.entry.lastEval ??= { pUp: 0.85 };
  await c.bot.settle(c.entry);
  const kinds = c.journal.filter((r) => r.kind === 'shadow' || r.kind === 'settle').map((r) => `${r.kind}:${r.strategy ?? ''}:${r.stillThere ?? ''}`);
  assert.deepEqual(kinds, ['shadow:cheap:', 'settle::']);
});
