// Hasil di Telegram = angka resmi Unhedged (Riwayat Pasar), bukan hanya hitungan fill bot.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';
import { tradesFromRecords } from '../src/analytics.js';
import { compareAccount, formatCompare } from '../src/reconcile.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const silent = { info() {}, warn() {}, error() {}, debug() {} };
const OPEN = { openerEnabled: true, openerUsd: 2, openerMinProb: 0.85, openerMinEdge: 0.06, openerMinPrice: 0.5, openerMaxPrice: 0.92, openerMaxSec: 240, openerPollMs: 0, openerMaxAttempts: 2, openerMaxDailyLossUsd: 6, openerLearnTrades: 20, openerAddSnipe: true, openerNotify: true };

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


/** Bot membeli pembuka 2 @ 0.80 (UP), terisi; market selesai UP. */
async function boughtAndResolved(history) {
  const s = await setup({ cfgExtra: { accountName: 'Akun1' } });
  await s.bot.tick();
  assert.equal(s.orders.length, 1);
  s.state.fills = [{ order_id: '1', side: 'bid', qty: 2, payment: -1.6, fee: 0.016 }];
  s.entry.paper = { side: 'up', price: 0.8, quantity: 2, fee: 0.016, strategy: 'opener' };
  s.entry.hasPosition = true;
  const upIdx = s.entry.sides.up.index;
  s.bot.api.market = async () => ({ market: { ...s.m, status: 'RESOLVED', winningOutcome: upIdx } });
  s.bot.api.history = history(upIdx, s);
  const msgs = [];
  s.bot.tg = { send: (m) => msgs.push(m) };
  const warns = [];
  s.bot.log.warn = (m) => warns.push(m);
  return { ...s, msgs, warns, upIdx };
}

test('settle: memakai biaya & pembayaran resmi Unhedged (termasuk beli manual di website)', async () => {
  const calls = [];
  const s = await boughtAndResolved((upIdx) => async (q) => {
    calls.push(q);
    return {
      positions: [
        // posisi resmi: 2 saham bot + 2.5 saham beli manual $2 = 4.5 saham, biaya $3.62
        { marketId: 'MKT1', marketType: 'ORDER_BOOK', outcomeIndex: upIdx, betAmount: '3.6200000000', payout: '4.5000000000', sellProceeds: '0', sharesAtExpiry: 4.5, isWinner: true },
        { marketId: 'LAIN', outcomeIndex: upIdx, betAmount: '50', payout: '0', sharesAtExpiry: 60, isWinner: false }, // market lain: diabaikan
      ],
    };
  });
  assert.equal(await s.bot.settle(s.entry), true);
  assert.deepEqual([calls[0].marketId, calls[0].status], ['MKT1', 'RESOLVED']);
  const rec = s.journal.find((r) => r.kind === 'settle');
  assert.deepEqual(rec.paper.official, { cost: 3.62, payout: 4.5, pnl: 0.88, rows: 1 });
  assert.equal(rec.paper.quantity, 4.5);
  // Bagian bot sendiri (fill order bot) tetap disimpan: posisi bot lain di market ini bisa dipisah di laporan `grok`
  assert.deepEqual(rec.paper.own, { side: 'up', quantity: 2, cost: 1.616 });
  const [t] = tradesFromRecords([rec]);
  assert.deepEqual([t.cost, Math.round(t.pnl * 100)], [3.62, 88]);
  const res = s.msgs.find((m) => /MENANG/.test(m));
  assert.ok(res, s.msgs.join('\n'));
  assert.match(res, /4\.50 saham @ 0\.80 \(biaya \$3\.62\) → <b>\+\$0\.88<\/b>/);
  assert.equal(s.bot.botTotals().pnl, 0.88);
  // Baris resmi hari ini: semua posisi akun (di sini juga market LAIN yang bukan dari bot)
  assert.match(res, /Hari ini \(bot\): \+\$0\.88[^\n]*\nResmi Unhedged hari ini: <b>[−-]\$49\.12<\/b> \(2 market\) · di luar bot [−-]\$50\.00/);
  s.bot.writeStatus();
  const st = JSON.parse(fs.readFileSync(path.join(s.bot.cfg.logDir, 'status.json'), 'utf8'));
  assert.deepEqual([st.official.pnl, st.official.n], [-49.12, 2]);
});

test('settle: riwayat resmi belum muncul -> tunggu, lalu pakai fill bot; API gagal -> langsung pakai fill bot', async () => {
  let n = 0;
  const s = await boughtAndResolved(() => async (q) => {
    if (q.marketId) n++;
    return { positions: [] };
  });
  for (let i = 0; i < 12; i++) assert.equal(await s.bot.settle(s.entry), false);
  assert.equal(await s.bot.settle(s.entry), true);
  assert.equal(n, 13);
  const rec = s.journal.find((r) => r.kind === 'settle');
  assert.equal(rec.paper.official, undefined);
  assert.equal(rec.paper.quantity, 2);
  assert.match(s.warns.join('\n'), /riwayat resmi Unhedged tidak tersedia/);

  const e = await boughtAndResolved(() => async () => {
    throw new Error('HTTP 403 scope');
  });
  assert.equal(await e.bot.settle(e.entry), true);
  assert.equal(e.journal.find((r) => r.kind === 'settle').paper.quantity, 2);
  assert.match(e.warns.join('\n'), /portfolio:read/);
});

test('cocokkan: selisih catatan bot vs Riwayat Pasar per market', async () => {
  const now = Date.now();
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-cocok-'));
  const settle = (marketId, endMs, side, quantity, price, outcomeUp) =>
    JSON.stringify({ kind: 'settle', v: 3, live: true, marketId, asset: 'CC', endMs, outcomeUp, checkpoints: [], paper: { side, quantity, price, fee: 0, strategy: 'opener' } });
  fs.writeFileSync(
    path.join(logDir, 'decisions.jsonl'),
    [
      settle('A', now - 3600_000, 'down', 3, 0.58, 0), // bot 3 @ 0.58, resmi 5.84 saham biaya 3.77
      settle('B', now - 7200_000, 'up', 2, 0.8, 1), // sama
      settle('C', now - 9000_000, 'up', 2, 0.8, 1), // tidak ada di Unhedged
    ].join('\n') + '\n',
  );
  const iso = (ms) => new Date(ms).toISOString();
  const api = {
    history: async (q) => {
      assert.equal(q.status, 'RESOLVED');
      return {
        positions: [
          { marketId: 'A', betAmount: '3.77', payout: '5.84', sharesAtExpiry: 5.84, isWinner: true, outcomeName: 'Down', market: { question: 'CC Up or Down 5 Min', resolutionTime: iso(now - 3600_000) } },
          { marketId: 'B', betAmount: '1.6', payout: '2', sharesAtExpiry: 2, isWinner: true, market: { question: 'BTC', resolutionTime: iso(now - 7200_000) } },
          { marketId: 'D', betAmount: '2', payout: '0', sharesAtExpiry: 3, isWinner: false, market: { question: 'SOL Up or Down 5 Min', resolutionTime: iso(now - 5400_000) } },
        ],
      };
    },
  };
  const r = await compareAccount({ name: 'Akun1', api, logDir, sinceMs: now - 12 * 3600_000, untilMs: now });
  assert.deepEqual(r.official.n, 3);
  assert.equal(r.bot.n, 3);
  assert.deepEqual(r.diffs.map((d) => d.kind).sort(), ['beda', 'hanya-bot', 'hanya-resmi']);
  const txt = formatCompare([r, { name: 'Akun2', error: 'HTTP 403' }], 12);
  assert.match(txt, /CC DOWN: Unhedged 5\.84 saham, biaya \$3\.77 → \+\$2\.07 \| bot 3 @ 0\.58 → \+\$1\.26/);
  assert.match(txt, /SOL Up or Down.*Unhedged 3 saham, biaya \$2\.00 → -\$2\.00 · bot TIDAK pernah order di market ini/);
  assert.match(txt, /DI LUAR BOT: 1 market \(bot tidak pernah order di sana\), biaya \$2\.00 → -\$2\.00/);
  assert.match(txt, /dicatat bot 2 @ 0\.80.*tidak ada di Unhedged/);
  assert.match(txt, /Akun2: tidak bisa dibaca \(HTTP 403\)/);
});

test('cocokkan: detail pembelian di luar bot (kapan, menit sebelum tutup, cara beli) + pola', async () => {
  const now = Date.now();
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-cocok2-'));
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), '');
  const endA = now - 3600_000;
  const endB = now - 7200_000;
  const api = {
    history: async () => ({
      positions: [
        { marketId: 'A', betAmount: '1.99', payout: '2.84', sharesAtExpiry: 2.84, market: { question: 'CC Up or Down 5 Min', resolutionTime: new Date(endA).toISOString() } },
        { marketId: 'B', betAmount: '1.98', payout: '0', sharesAtExpiry: 2.75, market: { question: 'BTC Up or Down 5 Min', resolutionTime: new Date(endB).toISOString() } },
      ],
    }),
    trades: async ({ marketId }) =>
      marketId === 'A'
        ? [
            { fill_id: 'a1', market_id: 'A', side: 'bid', qty: 2, price: '0.70', quote_quantity: '1.40', role: 'taker', transact_ts: endA - 180_000 },
            { fill_id: 'a2', market_id: 'A', side: 'bid', qty: 0.84, price: '0.70', quote_quantity: '0.59', role: 'taker', transact_ts: endA - 180_000 },
          ]
        : [{ fill_id: 'b1', market_id: 'B', side: 'bid', qty: 2.75, price: '0.72', quote_quantity: '1.98', role: 'taker', transact_ts: new Date(endB - 240_000).toISOString() }],
  };
  const r = await compareAccount({ name: 'Akun1', api, logDir, sinceMs: now - 12 * 3600_000, untilMs: now });
  const txt = formatCompare([r], 12);
  assert.match(txt, /dibeli \d\d:\d\d:\d\d WIB \(3\.0 menit sebelum tutup\) · 2\.84 saham @ 0\.70 = \$1\.99 · 2 fill · taker/);
  assert.match(txt, /dibeli \d\d:\d\d:\d\d WIB \(4\.0 menit sebelum tutup\) · 2\.75 saham @ 0\.72 = \$1\.98 · 1 fill · taker/);
  assert.match(txt, /POLA PEMBELIAN DI LUAR BOT \(2 contoh\): nominal ±\$1\.99 per market, harga 0\.70-0\.72, dibeli ±4\.0 menit sebelum tutup \(3\.0-4\.0\), taker/);
});
