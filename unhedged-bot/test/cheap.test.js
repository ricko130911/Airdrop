// Berbalik murah UANG ASLI (CHEAP_ENABLED, default mati): di 60 detik terakhir, model yakin >= 60% tetapi pasar
// masih menjual sisi itu < 0.50 -> beli kecil CHEAP_USD sekali per round, hanya bila round itu belum ada posisi.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';
import { decideCheap, CHEAP } from '../src/strategy.js';
import { RECORD_VERSION } from '../src/analytics.js';
import { collectCheapLive, summarizeCheapLive, formatShadow, summarizeOpenerShadow, summarizeSniperShadow } from '../src/shadow.js';
import { formatResults } from '../src/summary.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const silent = { info() {}, warn() {}, error() {}, debug() {} };
const CHEAP_ON = { openerEnabled: false, lateEnabled: false, snipeEnabled: false, snipeProbeEveryRound: false, cheapEnabled: true, cheapUsd: 1, cheapMaxDailyLossUsd: 5, cheapAssets: [], cheapNotify: false };

async function setup({ leftSec = 30, ask = '0.30', pUp = 0.7, cfgExtra = {} } = {}) {
  const m = structuredClone(fx);
  m.id = 'MKT1';
  const endMs = Date.now() + leftSec * 1000;
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  m.orderBookStats = { bestAskByOutcome: { Up: ask }, effectiveBestAskByOutcome: {} };
  const orders = [];
  const cancels = [];
  const state = { open: [], fills: [], pUp };
  const api = {
    feed: async () => ({ items: [{ type: 'market', market: m }] }),
    market: async () => ({ market: m }),
    placeOrder: async (o) => {
      orders.push(o);
      return { order: { id: String(orders.length), status: 'Placed' } };
    },
    openOrders: async () => state.open,
    cancelOrders: async (mk, ids) => {
      cancels.push(...ids);
      return {};
    },
    trades: async () => state.fills,
  };
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-cheap-'));
  const cfg = { ...loadConfig(), ...CHEAP_ON, dryRun: false, strategy: 'sniper', assets: ['BTC'], logDir, maxOpenExposureUsd: 200, telegramNotifyShots: false, ...cfgExtra };
  const journal = [];
  const bot = new Bot({ cfg, api, prices: { setAssetSource() {}, series: async () => null, twap: async () => null }, log: { ...silent, journal: (r) => journal.push(r) } });
  bot.account.available = 1000;
  bot.lastRisk = Date.now();
  bot.computeProbability = async (entry) => {
    entry.strike = { value: 68714.62, final: true, source: 'tes' };
    return { pUp: state.pUp, zUp: 0.5, spot: 68800, sigma: 0.001, dataOk: true, knownCount: 30, elapsed: 30 };
  };
  await bot.refreshMarkets();
  const entry = bot.markets.get('MKT1');
  return { bot, entry, orders, cancels, state, journal };
}

test('decideCheap: aturan sama dengan bayangan berbalik murah; modal uang asli dari CHEAP_USD', () => {
  const book = { up: { bestAsk: 0.3 }, down: { bestAsk: 0.72 } };
  const d = decideCheap({ pUp: 0.7, pUpRaw: 0.72, book, feeRate: 0.05, feeModel: 'official', usd: 1 });
  assert.equal(d.action, 'buy');
  assert.deepEqual([d.strategy, d.side, d.price, d.quantity, d.fillsNow], ['cheap', 'up', 0.3, 3, true]); // $1 / (0.30 + fee 0.0105)
  assert.equal(decideCheap({ pUp: 0.7, pUpRaw: 0.72, book, feeRate: 0.05, feeModel: 'official' }).quantity, 6); // bayangan $2
  assert.equal(CHEAP.usd, 2);
  // Yakin = yang paling hati-hati (mentah 0.58 < 60%)
  assert.equal(decideCheap({ pUp: 0.7, pUpRaw: 0.58, book, feeRate: 0.05, feeModel: 'official', usd: 1 }).code, 'unsure');
  assert.equal(decideCheap({ pUp: 0.7, pUpRaw: 0.7, book: { up: { bestAsk: 0.5 } }, usd: 1 }).code, 'not_cheap');
  assert.equal(decideCheap({ pUp: 0.7, pUpRaw: 0.7, book: { up: { bestAsk: 0.58 } }, usd: 1 }).code, 'not_cheap');
  assert.equal(decideCheap({ pUp: 0.6, pUpRaw: 0.6, book: { up: { bestAsk: 0.49 } }, feeRate: 0.05, feeModel: 'official', usd: 1 }).code, 'thin_ev');
  assert.equal(decideCheap({ pUp: 0.7, pUpRaw: 0.7, book: { up: { bestAsk: null } }, usd: 1 }).code, 'no_ask');
  assert.equal(decideCheap({ pUp: 0.7, pUpRaw: 0.7, book, usd: 1, exposureLeftUsd: 0.2 }).code, 'size');
  // Arah DOWN: pUp rendah, beli DOWN yang murah
  const dn = decideCheap({ pUp: 0.25, pUpRaw: 0.3, book: { up: { bestAsk: 0.8 }, down: { bestAsk: 0.2 } }, feeRate: 0.05, feeModel: 'official', usd: 1 });
  assert.deepEqual([dn.side, dn.price, dn.quantity], ['down', 0.2, 4]);
});

test('berbalik murah uang asli: default mati; bila aktif membeli $1 sekali per round', async () => {
  const off = await setup({ cfgExtra: { cheapEnabled: false } });
  await off.bot.tick();
  assert.equal(off.orders.length, 0);
  assert.equal(loadConfig().cheapEnabled, false);

  const { bot, entry, orders, journal } = await setup();
  await bot.tick();
  assert.equal(orders.length, 1);
  assert.deepEqual([orders[0].price, orders[0].quantity, orders[0].outcome, orders[0].side], ['0.30', 3, 'out_0', 'bid']);
  const o = journal.find((r) => r.kind === 'order');
  assert.deepEqual([o.strategy, o.side, o.live], ['cheap', 'up', true]);
  assert.deepEqual(entry.cheapLive, { side: 'up', orderIds: ['1'] });
  assert.equal(entry.paper.strategy, 'cheap');
  assert.match(entry.lastDecision, /berbalik murah: BELI UP @ 0\.30 · \$0\.90 · yakin 70\.0%/);
  await bot.tick();
  await bot.tick();
  assert.equal(orders.length, 1); // satu pembelian per market
  assert.equal(entry.hasPosition, true); // order hilang dari daftar order terbuka = terisi
  assert.ok(journal.some((r) => r.kind === 'shadow' && r.strategy === 'cheap' && r.quantity === 6)); // bayangan $2 tetap ada
});

test('berbalik murah uang asli: hanya di 60 detik terakhir, harga < 0.50, yakin >= 60%, aset terpilih, round tanpa posisi', async () => {
  const cases = [
    [{ leftSec: 75 }, 'di luar jendela 60 detik'],
    [{ leftSec: 3 }, 'sudah lewat batas tembak (SNIPE_MIN_SEC)'],
    [{ ask: '0.50' }, 'tidak murah'],
    [{ pUp: 0.55 }, 'kurang yakin'],
    [{ ask: '0.49', pUp: 0.6 }, 'untung tipis'],
    [{ cfgExtra: { cheapAssets: ['CC'] } }, 'aset tidak dipilih'],
  ];
  for (const [opts, why] of cases) {
    const s = await setup(opts);
    await s.bot.tick();
    assert.equal(s.orders.length, 0, why);
  }
  // Sudah memegang posisi di round ini (mis. dari pembuka): tidak menambah
  const held = await setup();
  held.entry.hasPosition = true;
  await held.bot.tick();
  assert.equal(held.orders.length, 0);
  // Jendela 60 detik tetap dipantau walau pembuka mati (sebelum jendela sniper 45 detik)
  const early = await setup({ leftSec: 55 });
  await early.bot.tick();
  assert.equal(early.orders.length, 1);
});

test('berbalik murah uang asli: order yang tidak langsung terisi dibatalkan, tidak dikejar, tidak dihitung', async () => {
  const { bot, entry, orders, cancels, state, journal } = await setup();
  await bot.tick();
  assert.equal(orders.length, 1);
  state.open = [{ id: '1', market_id: 'MKT1', side: 'bid', price: '0.30', quantity: 3, cum_quantity: 0 }];
  await bot.tick(); // penjual sudah hilang: order masih terbuka -> dibatalkan, fill dicek
  assert.deepEqual(cancels, ['1']);
  assert.equal(entry.order, null);
  assert.equal(entry.hasPosition, false);
  assert.equal(entry.paper, null);
  state.open = [];
  await bot.tick();
  await bot.tick();
  assert.equal(orders.length, 1); // tidak mencoba lagi di round yang sama
  assert.equal(journal.filter((r) => r.kind === 'order').length, 1);
});

test('berbalik murah uang asli: fill dicatat strategi cheap walau pembuka sempat mencoba di round itu', async () => {
  const { bot, entry, state } = await setup();
  entry.opener = { side: 'up', orderIds: ['99'], added: false, late: false };
  entry.cheapLive = { side: 'up', orderIds: ['1'] };
  entry.orderIds = ['99', '1'];
  entry.paper = { side: 'up', price: 0.3, quantity: 3, fee: 0.03, strategy: 'cheap' };
  state.fills = [{ order_id: '1', side: 'bid', qty: 3, payment: -0.9, fee: 0.0315 }];
  await bot.reconcileFills(entry);
  assert.equal(entry.paper.strategy, 'cheap');
  assert.equal(entry.paper.quantity, 3);
  assert.equal(entry.hasPosition, true);
  // Tanpa fill berbalik murah, aturan pembuka lama tetap berlaku
  const b = await setup();
  b.entry.opener = { side: 'up', orderIds: ['5'], added: false, late: false };
  b.entry.orderIds = ['5'];
  b.state.fills = [{ order_id: '5', side: 'bid', qty: 2, payment: -1.6, fee: 0.01 }];
  await b.bot.reconcileFills(b.entry);
  assert.equal(b.entry.paper.strategy, 'opener');
});

test('berbalik murah uang asli: rem rugi harian termasuk modal yang sedang dipertaruhkan; terpisah dari pembuka', async () => {
  // Rugi pembuka tidak menghentikan berbalik murah
  const a = await setup();
  a.bot.recentTrades.push({ ts: new Date().toISOString(), pnl: -9, won: false, strategy: 'opener' });
  await a.bot.tick();
  assert.equal(a.orders.length, 1);

  // Rugi berbalik murah $4.50 + pembelian ~$0.93 > $5: berhenti, satu pesan Telegram
  const b = await setup();
  const msgs = [];
  b.bot.tg = { send: (m) => msgs.push(m) };
  b.bot.recentTrades.push({ ts: new Date().toISOString(), pnl: -4.5, won: false, strategy: 'cheap' });
  await b.bot.tick();
  b.entry.openerEvalAt = 0;
  await b.bot.tick();
  assert.equal(b.orders.length, 0);
  assert.match(b.entry.lastDecision, /berbalik murah: rem/);
  assert.equal(msgs.filter((m) => /Rem berbalik murah aktif/.test(m)).length, 1);
  assert.equal(b.bot.todayStats().cheapPnl, -4.5);

  // Rugi kemarin tidak dihitung
  const y = await setup();
  y.bot.recentTrades.push({ ts: new Date(Date.now() - 86_400_000).toISOString(), pnl: -5, won: false, strategy: 'cheap' });
  await y.bot.tick();
  assert.equal(y.orders.length, 1);

  // Modal berbalik murah yang masih dipertaruhkan di market lain ikut dihitung: rugi $2 + dipertaruhkan $2.40 + ~$0.93 > $5
  const c = await setup();
  c.bot.recentTrades.push({ ts: new Date().toISOString(), pnl: -2, won: false, strategy: 'cheap' });
  c.bot.markets.set('OTHER', { market: { id: 'OTHER' }, window: { endMs: Date.now() + 600_000, startMs: Date.now() + 300_000 }, cheapLive: { side: 'up', orderIds: ['x'] }, hasPosition: true, paper: { strategy: 'cheap', price: 0.4, quantity: 6, fee: 0 } });
  assert.ok(Math.abs(c.bot.cheapAtRisk() - 2.4) < 1e-9);
  await c.bot.tick();
  assert.equal(c.orders.length, 0);
  assert.match(c.entry.lastDecision, /menunggu posisi berbalik murah lain selesai/);
});

test('config: CHEAP_* default mati, divalidasi bila diaktifkan', () => {
  const keys = ['CHEAP_ENABLED', 'CHEAP_USD', 'CHEAP_MAX_DAILY_LOSS_USD', 'CHEAP_ASSETS', 'ENV_FILE'];
  const saved = Object.fromEntries(keys.map((k) => [k, process.env[k]]));
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-cheap-cfg-'));
  fs.writeFileSync(path.join(dir, '.env'), '');
  try {
    process.env.ENV_FILE = path.join(dir, '.env');
    for (const k of keys.slice(0, 4)) delete process.env[k];
    const d = loadConfig();
    assert.deepEqual([d.cheapEnabled, d.cheapUsd, d.cheapMaxDailyLossUsd, d.cheapAssets, d.cheapNotify], [false, 1, 5, [], true]);
    process.env.CHEAP_ENABLED = 'true';
    process.env.CHEAP_ASSETS = 'btc, cc';
    assert.deepEqual(loadConfig().cheapAssets, ['BTC', 'CC']);
    process.env.CHEAP_USD = '10';
    assert.throws(() => loadConfig(), /CHEAP_USD/);
    process.env.CHEAP_USD = '1';
    process.env.CHEAP_MAX_DAILY_LOSS_USD = '0';
    assert.throws(() => loadConfig(), /CHEAP_MAX_DAILY_LOSS_USD/);
    delete process.env.CHEAP_ENABLED;
    assert.equal(loadConfig().cheapEnabled, false); // tanpa CHEAP_ENABLED tidak divalidasi & tetap mati
  } finally {
    for (const k of keys) {
      if (saved[k] === undefined) delete process.env[k];
      else process.env[k] = saved[k];
    }
  }
});

test('laporan bayangan: berbalik murah UANG ASLI = order dikirim, terisi (hasil), tidak terisi (seandainya)', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-cheap-live-'));
  const end = Date.parse('2026-12-15T10:05:00Z');
  const iso = (ms) => new Date(ms).toISOString();
  const settle = (id, outcomeUp, paper, endMs) => ({ kind: 'settle', v: RECORD_VERSION, live: true, ts: iso(endMs + 30_000), marketId: id, asset: 'BTC', endMs, outcomeUp, paper });
  const order = (id, side, price, endMs) => ({ ts: iso(endMs - 40_000), kind: 'order', live: true, marketId: id, asset: 'BTC', strategy: 'cheap', side, price, quantity: 3, prob: 0.7, secondsLeft: 40.2 });
  const recs = [
    order('M1', 'up', 0.3, end),
    settle('M1', 1, { side: 'up', price: 0.3, quantity: 3, fee: 0.03, strategy: 'cheap', reconciled: true }, end), // terisi, menang
    order('M2', 'down', 0.25, end + 300_000),
    settle('M2', 0, null, end + 300_000), // tidak terisi, seandainya menang
    order('M3', 'up', 0.4, end + 600_000),
    settle('M3', 0, { side: 'up', price: 0.4, quantity: 2, fee: 0.02, strategy: 'cheap', reconciled: true }, end + 600_000), // terisi, kalah
    { ts: iso(end), kind: 'order', live: false, marketId: 'D1', strategy: 'cheap', side: 'up', price: 0.3 }, // simulasi: diabaikan
    { ts: iso(end), kind: 'order', live: true, marketId: 'P1', strategy: 'opener', side: 'up', price: 0.8 }, // bukan berbalik murah
    settle('P1', 1, { side: 'up', price: 0.8, quantity: 2, fee: 0.02, strategy: 'opener' }, end),
  ];
  fs.writeFileSync(path.join(dir, 'decisions.jsonl'), recs.map((r) => JSON.stringify(r)).join('\n') + '\n');
  const list = collectCheapLive([{ name: 'Akun4', logDir: dir }], end - 3600_000);
  assert.deepEqual(list.map((t) => [t.marketId, t.filled, t.won, t.wouldWin]), [['M1', true, true, true], ['M2', false, false, true], ['M3', true, false, false]]);
  assert.ok(Math.abs(list[0].pnl - (3 - 0.93)) < 1e-9);
  assert.equal(collectCheapLive([{ name: 'Akun4', logDir: dir }], end + 3600_000).length, 0);
  const s = summarizeCheapLive(list);
  assert.deepEqual([s.n, s.filled.n, s.filled.wins, s.missed.n, s.missed.wouldWin], [3, 2, 1, 1, 1]);
  const txt = formatShadow({ opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), cheapLive: s, days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(txt, /BERBALIK MURAH UANG ASLI/);
  assert.match(txt, /Order dikirim 3 · TERISI 2 \(67%\) · tidak terisi 1/);
  assert.match(txt, /Yang terisi \(uang asli\)\s+2 posisi · menang  50% · {3}\+\$1\.25/);
  assert.match(txt, /seandainya terisi: 1 menang · 0 kalah/);
  assert.match(txt, /Akun4 BTC DOWN @ 0\.25 yakin 70% sisa 40 dtk → tidak terisi \(seandainya MENANG\)/);
  assert.match(txt, /Akun4 BTC UP @ 0\.30 .* → TERISI 3 saham @ 0\.30 → MENANG \+\$2\.07/);
  const empty = formatShadow({ opener: summarizeOpenerShadow([]), calNow: new Map(), sniper: summarizeSniperShadow([]), cheapLive: summarizeCheapLive([]), days: 7, minEdge: 0.06, sniperOn: false });
  assert.match(empty, /Belum ada order uang asli yang selesai/);
});

test('laporan hasil: strategi cheap diberi label "berbalik murah"', () => {
  const txt = formatResults([{ name: 'Akun4', by: { cheap: { n: 2, wins: 1, pnl: 1.25 } }, sent: { cheap: new Set(['a', 'b']).size } }], 24);
  assert.match(txt, /berbalik murah 1\/2 menang \+\$1\.25/);
});
