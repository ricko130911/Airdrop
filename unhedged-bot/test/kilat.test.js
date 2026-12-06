// Mode kilat (BOOK_SOURCE=gateway): bot melihat penjual lewat order book langsung dan menembak seketika.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Bot } from '../src/bot.js';
import { LiveBook } from '../src/livebook.js';
import { loadConfig } from '../src/config.js';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const silent = { info() {}, warn() {}, error() {}, debug() {}, journal() {} };

/** Gateway palsu (WebSocket) dengan order book kosong; tes mendorong perubahan lewat gw.push(). */
function fakeGateway() {
  const gw = { sockets: [], sent: [], eventId: 100 };
  gw.WS = class {
    constructor() {
      gw.sockets.push(this);
      setTimeout(() => this.onopen?.(), 1);
    }
    send(s) {
      const msg = JSON.parse(s);
      gw.sent.push(msg);
      if (msg.method === 'subscribe') this.push({ id: msg.id, result: { subscribed: true } });
      if (msg.method === 'snapshot') this.push({ id: msg.id, result: { cur_event_id: gw.eventId, orderbooks: [{ outcome: 'out_0', asks: [], bids: [] }, { outcome: 'out_1', asks: [], bids: [] }] } });
    }
    push(obj) {
      this.onmessage?.({ data: JSON.stringify(obj) });
    }
    close() {}
  };
  gw.update = (marketId, updates) => gw.sockets.at(-1).push({ msg: 'snapshot_update', event_id: ++gw.eventId, market_id: marketId, updates });
  return gw;
}

/** Bot LIVE (API palsu) dengan satu market BTC 5 menit yang tutup `leftSec` detik lagi. */
async function setup({ leftSec = 30, gateway = true, restBook = null } = {}) {
  const endMs = Date.now() + leftSec * 1000;
  const m = structuredClone(fx);
  m.id = 'MKT1';
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  m.orderBookStats = restBook ?? { bestAskByOutcome: {}, effectiveBestAskByOutcome: {} };
  const orders = [];
  const calls = { market: 0 };
  const api = {
    feed: async () => ({ items: [{ type: 'market', market: m }] }),
    market: async () => {
      calls.market++;
      return { market: m };
    },
    placeOrder: async (o) => {
      orders.push(o);
      return { order: { id: String(orders.length), status: 'Placed' } };
    },
    openOrders: async () => [],
    cancelOrders: async () => ({}),
    trades: async () => [],
  };
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-kilat-'));
  const cfg = { ...loadConfig(), dryRun: false, assets: ['BTC'], logDir, maxOpenExposureUsd: 200, snipeUsd: 30, snipeMaxUsd: 50, snipeLockedUsd: 50, snipeMinPrice: 0.93, telegramNotifyShots: false };
  const gw = fakeGateway();
  const liveBook = gateway ? new LiveBook({ WebSocketImpl: gw.WS, url: 'wss://test', sendGapMs: 1, housekeepMs: 50 }) : null;
  liveBook?.start();
  const journal = [];
  const log = { ...silent, journal: (r) => journal.push(r) };
  const bot = new Bot({ cfg, api, prices: { setAssetSource() {} }, log, liveBook });
  bot.account.available = 1000;
  bot.lastRisk = Date.now(); // lewati panggilan saldo/posisi
  // Peluang model: UP hampir pasti (jarak aman 6σ) — tanpa sumber harga asli
  bot.computeProbability = async (entry) => {
    entry.strike = { value: 68714.62, final: true, source: 'tes' };
    return { pUp: 0.999, zUp: 6, spot: 68800, sigma: 0.001, dataOk: true, knownCount: 30, elapsed: 30 };
  };
  await bot.refreshMarkets();
  const entry = bot.markets.get('MKT1');
  // 6 detik riwayat arah harga yang stabil (syarat pengaman "harga tidak berbalik")
  entry.zHist = [6, 5, 4, 3, 2, 1].map((s) => ({ at: Date.now() - s * 1000, z: 6 }));
  if (liveBook) {
    bot.syncLiveBook();
    await sleep(25);
  }
  return { bot, entry, api, orders, calls, gw, liveBook, journal };
}

test('kilat: penjual muncul di order book langsung -> bot menembak seketika, tanpa menunggu tick', async () => {
  const { bot, entry, orders, gw, liveBook, journal } = await setup();
  assert.ok(liveBook.isReady('MKT1'));
  await bot.tick(); // evaluasi biasa: belum ada penjual
  assert.equal(orders.length, 0);
  assert.equal(entry.bookSource, 'gateway');
  assert.match(entry.lastDecision, /tidak ada penjual/);

  // Penjual UP 0.96 x 8 muncul: tembakan terjadi dari event WebSocket itu sendiri
  gw.update('MKT1', [{ price: 0.96, quantity: '8.00', side: 'ask', outcome: 'out_0' }]);
  await sleep(5);
  assert.equal(orders.length, 1);
  assert.equal(orders[0].price, '0.96');
  assert.equal(orders[0].outcome, 'out_0');
  // Taruhan terkunci $50 (~51 kontrak) dibatasi ke 8 kontrak yang benar-benar dijual
  assert.equal(orders[0].quantity, 8);
  const rec = journal.find((r) => r.kind === 'order');
  assert.equal(rec.fast, true);
  assert.deepEqual(rec.depthCapped, { wanted: 51, available: 8 });

  // Penjual lain muncul: order sebelumnya masih tercatat -> tidak menembak dobel
  gw.update('MKT1', [{ price: 0.95, quantity: '20.00', side: 'ask', outcome: 'out_0' }]);
  await sleep(5);
  assert.equal(orders.length, 1);
  liveBook.stop();
});

test('kilat: market sedang diproses tick -> tidak ada order dobel, dievaluasi ulang setelahnya', async () => {
  const { bot, entry, orders, gw, liveBook } = await setup();
  await bot.tick();
  entry.busy = true; // tick sedang berjalan untuk market ini
  gw.update('MKT1', [{ price: 0.97, quantity: '40.00', side: 'ask', outcome: 'out_0' }]);
  await sleep(5);
  assert.equal(orders.length, 0);
  assert.equal(entry.retrigger, true);
  entry.busy = false;
  // tick berikutnya: market diproses (menembak) lalu pemicu ulang tidak menembak lagi
  await bot.tick();
  assert.equal(orders.length, 1);
  assert.equal(orders[0].quantity, 40);
  liveBook.stop();
});

test('kilat: syarat sniper tetap berlaku (penjual murah < 0.93 tidak ditembak)', async () => {
  const { bot, orders, gw, liveBook } = await setup();
  await bot.tick();
  gw.update('MKT1', [{ price: 0.9, quantity: '50.00', side: 'ask', outcome: 'out_0' }]);
  await sleep(5);
  assert.equal(orders.length, 0);
  liveBook.stop();
});

test('kilat: REST hanya dipanggil sesekali setelah harga acuan final', async () => {
  const { bot, calls, liveBook } = await setup();
  for (let i = 0; i < 4; i++) await bot.tick();
  assert.equal(calls.market, 1); // tick pertama (acuan belum final), berikutnya dari gateway
  liveBook.stop();
});

test('kilat: gateway terputus -> otomatis kembali memakai REST', async () => {
  const { bot, entry, calls, gw, liveBook, orders } = await setup({ restBook: { bestAskByOutcome: { Up: '0.96' }, effectiveBestAskByOutcome: {} } });
  await bot.tick();
  assert.equal(entry.bookSource, 'gateway');
  assert.equal(orders.length, 0); // gateway: tidak ada penjual
  gw.sockets.at(-1).onclose?.({ code: 1006 });
  await bot.tick();
  assert.equal(entry.bookSource, 'rest');
  assert.ok(calls.market >= 2);
  assert.equal(orders.length, 1); // REST melihat penjual 0.96
  liveBook.stop();
});

test('mode REST (default) tidak berubah: tanpa LiveBook, tanpa batas kedalaman', async () => {
  const { bot, entry, orders, calls } = await setup({ gateway: false, restBook: { bestAskByOutcome: { Up: '0.96' }, effectiveBestAskByOutcome: {} } });
  assert.equal(bot.liveBook, null);
  await bot.tick();
  assert.equal(entry.bookSource, 'rest');
  assert.equal(calls.market, 1);
  assert.equal(orders.length, 1);
  assert.equal(orders[0].quantity, 51); // taruhan terkunci $50 penuh seperti sebelumnya
});
