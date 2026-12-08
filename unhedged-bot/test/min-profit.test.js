// SNIPE_MIN_PROFIT_USD: modal sniper dinaikkan secukupnya agar untung bila menang >= target;
// tembakan dilewati bila modal yang diperlukan > SNIPE_MIN_PROFIT_MAX_USD atau penjual terlalu sedikit.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { decideSnipe, feeFor } from '../src/strategy.js';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';

const cfg = { snipeMinProb: 0.97, snipeMaxPrice: 0.97, snipeMinPrice: 0.93, snipeMinEv: 0.015, snipeUsd: 3, snipeMaxUsd: 10, snipeLockedUsd: 6, feeModel: 'official', snipeCheapPrice: 0.93, snipeCheapMinProb: 0.995 };
const book = (a) => ({ up: { bestAsk: a }, down: { bestAsk: null } });
const win = (d) => d.quantity * (1 - d.price - feeFor(d.price, 0.05, 'official'));

test('untung minimal: mati (0) = ukuran lama; aktif = modal dinaikkan sampai untung >= $0.5 di tiap harga', () => {
  const off = decideSnipe({ prob: 0.999, side: 'up', book: book(0.96), feeRate: 0.05, cfg, exposureLeftUsd: 100 });
  assert.equal(off.quantity, 3); // $3 di 0.96 -> untung hanya ~$0.11
  const on = { ...cfg, snipeMinProfitUsd: 0.5, snipeMinProfitMaxUsd: 20 };
  const want = { 0.93: 8, 0.95: 11, 0.96: 14, 0.97: 18 };
  for (const [ask, qty] of Object.entries(want)) {
    const d = decideSnipe({ prob: 0.999, side: 'up', book: book(Number(ask)), feeRate: 0.05, cfg: on, exposureLeftUsd: 100 });
    assert.equal(d.action, 'buy', ask);
    assert.equal(d.quantity, qty, ask);
    assert.ok(win(d) >= 0.5, `${ask}: untung ${win(d)}`);
    assert.ok(win({ ...d, quantity: qty - 1 }) < 0.5, `${ask}: tidak berlebihan`);
    assert.match(d.sizing.tier, /untung minimal \$0\.5/);
  }
  // Modal lama sudah lebih besar dari yang diperlukan: tidak dikecilkan
  const big = decideSnipe({ prob: 0.999, side: 'up', book: book(0.95), feeRate: 0.05, cfg: { ...on, snipeUsd: 30, snipeMaxUsd: 30 }, exposureLeftUsd: 100 });
  assert.equal(big.quantity, 31);
});

test('untung minimal: lewati bila modal yang diperlukan > batas atau saldo/exposure tidak cukup', () => {
  const on = { ...cfg, snipeMinProfitUsd: 0.5, snipeMinProfitMaxUsd: 15 };
  const pricey = decideSnipe({ prob: 0.999, side: 'up', book: book(0.97), feeRate: 0.05, cfg: on, exposureLeftUsd: 100 });
  assert.deepEqual([pricey.action, pricey.code], ['skip', 'min_profit']);
  assert.match(pricey.reason, /perlu modal \$17\.49 > batas \$15/);
  const poor = decideSnipe({ prob: 0.999, side: 'up', book: book(0.95), feeRate: 0.05, cfg: on, exposureLeftUsd: 6 });
  assert.deepEqual([poor.action, poor.code], ['skip', 'min_profit']);
  assert.match(poor.reason, /hanya cukup untuk untung \$0\.29/);
});

test('untung minimal di bot: penjual hanya sedikit (untung < target) -> tembakan dilewati; cukup -> menembak', async () => {
  const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
  const run = async (depth) => {
    const m = structuredClone(fx);
    m.id = 'MKT1';
    const endMs = Date.now() + 30_000;
    m.endTime = new Date(endMs).toISOString();
    m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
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
    const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-minprofit-'));
    const c = { ...loadConfig(), dryRun: false, strategy: 'sniper', assets: ['BTC'], logDir, maxOpenExposureUsd: 200, snipeUsd: 3, snipeMaxUsd: 10, snipeLockedUsd: 6, snipeMinPrice: 0.93, snipeMinProfitUsd: 0.5, snipeMinProfitMaxUsd: 20, feeModel: 'official', feeRate: 0.05, snipeProbeEveryRound: false, telegramNotifyShots: false };
    const bot = new Bot({ cfg: c, api, prices: { setAssetSource() {}, series: async () => null, twap: async () => null }, log: { info() {}, warn() {}, error() {}, debug() {}, journal() {} } });
    bot.account.available = 1000;
    bot.lastRisk = Date.now();
    await bot.refreshMarkets();
    const entry = bot.markets.get('MKT1');
    entry.strike = { value: 68714.62, final: true, source: 'tes' };
    entry.zHist = [6, 5, 4, 3, 2, 1].map((s) => ({ at: Date.now() - s * 1000, z: 6 }));
    bot.liveBook = { top: () => ({ up: { bestAsk: 0.96 }, down: { bestAsk: null } }), depth: () => depth };
    await bot.handleSnipe(entry, 30, { pUp: 0.999, zUp: 6, dataOk: true, knownCount: 30, elapsed: 30 }, 0.999, '[t]', '', 100);
    return { orders, entry };
  };
  const thin = await run(5);
  assert.equal(thin.orders.length, 0);
  assert.match(thin.entry.lastDecision, /untung bila menang hanya \$0\.[12]\d < \$0\.5 \(penjual hanya 5 kontrak\)/);
  const deep = await run(100);
  assert.equal(deep.orders.length, 1);
  // Fee mengikuti market (fixture); jumlah = paling sedikit kontrak yang memberi untung >= $0.5
  const per = 1 - 0.96 - feeFor(0.96, deep.entry.feeRate, 'official');
  assert.deepEqual([deep.orders[0].price, deep.orders[0].quantity], ['0.96', Math.ceil(0.5 / per - 1e-9)]);
  assert.ok(deep.orders[0].quantity * per >= 0.5);
});
