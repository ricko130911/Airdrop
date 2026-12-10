// Pengaman sniper "data segar" (SNIPE_FRESH_GUARD) + laporan cek-pengaman.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { freshCheck } from '../src/sniperguard.js';
import { collectSniperShots, attachPaths, summarizeGuard, formatGuardCheck } from '../src/guardcheck.js';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';

const END = Date.UTC(2026, 11, 10, 5, 10); // tutup market
const FROM = END - 120_000;
// closes[i] = detik FROM + i*1000; tembakan di END - left detik
const series = (left, fn) => Array.from({ length: (END - left * 1000 - FROM) / 1000 }, (_, i) => fn(FROM + i * 1000));
const at = (left) => END - left * 1000;
const cfg = { minZ: 5, momentumSec: 10, momentumFrac: 0.3 };

test('freshCheck: kejadian ETH 12:10 (TWAP berjalan di atas acuan, harga turun ke batas) -> ditahan', () => {
  const strike = 1480.3747;
  // 60 dtk jendela mulai END-60s: 31 dtk pertama 1481.1, lalu turun lurus ke 1480.43 saat sisa 19 dtk
  const closes = series(19, (t) => {
    const left = (END - t) / 1000;
    if (left > 30) return 1481.1;
    return 1481.1 - ((30 - left) / 11) * 0.67;
  });
  const g = freshCheck({ closes, fromMs: FROM, nowMs: at(19), endMs: END, strike, side: 'up', ...cfg });
  assert.equal(g.knownCount, 41);
  assert.equal(g.rem, 19);
  assert.equal(g.ok, false);
  assert.equal(g.code, 'fresh_move');
  assert.match(g.reason, /harga bergerak 0\.0\d\d% ke arah batas dalam 10 dtk/);
  // Harga datar jauh di atas acuan: aman
  const calm = series(19, () => strike * 1.002);
  const ok = freshCheck({ closes: calm, fromMs: FROM, nowMs: at(19), endMs: END, strike, side: 'up', ...cfg });
  assert.equal(ok.ok, true);
  assert.equal(ok.z, Infinity);
});

test('freshCheck: BTC naik cepat ke acuan saat bot beli DOWN; ruang negatif; z sempit; hasil pasti', () => {
  const strike = 48779.84;
  // Seperti 12:25: TWAP 48 dtk ±48771.5 (di bawah acuan), lalu harga naik $1.7/dtk 15 dtk terakhir ke 48768.5
  const rising = series(12, (t) => {
    const left = (END - t) / 1000;
    return left > 27 ? 48778.27 : 48743 + (28 - left) * 1.7;
  });
  const g = freshCheck({ closes: rising, fromMs: FROM, nowMs: at(12), endMs: END, strike, side: 'down', ...cfg });
  assert.equal(g.ok, false);
  assert.equal(g.code, 'fresh_move');
  // Harga terbaru sudah di atas batas rata-rata sisa detik -> ruang negatif
  const above = series(12, (t) => ((END - t) / 1000 > 15 ? strike - 10 : strike + 60));
  assert.equal(freshCheck({ closes: above, fromMs: FROM, nowMs: at(12), endMs: END, strike, side: 'down', ...cfg }).code, 'fresh_room');
  // Harga bergerak naik-turun besar tetapi tanpa arah, ruang sempit -> z kecil
  const noisy = series(12, (t) => strike - 20 + (((t / 1000) % 2) ? 15 : -15));
  const z = freshCheck({ closes: noisy, fromMs: FROM, nowMs: at(12), endMs: END, strike, side: 'down', ...cfg });
  assert.equal(z.code, 'fresh_z');
  assert.ok(z.z > 0 && z.z < 5);
  // Batas bawah volatilitas dari model ikut dipakai
  const flat = series(12, () => strike - 20);
  assert.equal(freshCheck({ closes: flat, fromMs: FROM, nowMs: at(12), endMs: END, strike, side: 'down', ...cfg }).ok, true);
  assert.equal(freshCheck({ closes: flat, fromMs: FROM, nowMs: at(12), endMs: END, strike, side: 'down', ...cfg, sigmaFloor: 0.0002 }).code, 'fresh_z');
  // Data kurang / jendela tidak tercakup -> null (bot tidak menembak)
  assert.equal(freshCheck({ closes: flat, fromMs: END - 30_000, nowMs: at(12), endMs: END, strike, side: 'down', ...cfg }), null);
  assert.equal(freshCheck({ closes: [null, ...flat.slice(1)], fromMs: FROM, nowMs: at(12), endMs: END, strike, side: 'down', ...cfg }), null);
});

test('bot: SNIPE_FRESH_GUARD menahan tembakan saat harga terbaru menuju batas; aman -> menembak; mati -> seperti biasa', async () => {
  const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
  const strike = 68714.62;
  const run = async (guard, priceAt, extra = {}) => {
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
    const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-fresh-'));
    const c = { ...loadConfig(), dryRun: false, strategy: 'sniper', assets: ['BTC'], logDir, maxOpenExposureUsd: 200, snipeUsd: 3, snipeMaxUsd: 3, snipeMinPrice: 0.9, feeModel: 'official', feeRate: 0.05, snipeProbeEveryRound: false, telegramNotifyShots: false, snipeFreshGuard: guard, ...extra };
    const asked = [];
    const prices = {
      setAssetSource() {},
      series: async () => null,
      twap: async () => null,
      recentCloses: async (asset, fromMs, toMs) => {
        asked.push([asset, fromMs, toMs]);
        const closes = [];
        for (let t = fromMs; t < toMs; t += 1000) closes.push(priceAt((endMs - t) / 1000));
        return { closes, fromMs, source: 'tes' };
      },
    };
    const journal = [];
    const bot = new Bot({ cfg: c, api, prices, log: { info() {}, warn() {}, error() {}, debug() {}, journal: (r) => journal.push(r) } });
    bot.account.available = 1000;
    bot.lastRisk = Date.now();
    await bot.refreshMarkets();
    const entry = bot.markets.get('MKT1');
    entry.strike = { value: strike, final: true, source: 'tes' };
    entry.zHist = [6, 5, 4, 3, 2, 1].map((s) => ({ at: Date.now() - s * 1000, z: 6 }));
    bot.liveBook = { top: () => ({ up: { bestAsk: 0.96 }, down: { bestAsk: null } }), depth: () => 100 };
    for (let i = 0; i < (extra.rounds ?? 1); i++) await bot.handleSnipe(entry, 30, { pUp: 0.999, zUp: 6, dataOk: true, knownCount: 30, elapsed: 30, sigma: 0 }, 0.999, '[t]', '', 100);
    return { orders, entry, asked, shadow: journal.filter((r) => r.kind === 'shadow') };
  };
  // Harga turun cepat ke acuan dalam 10 dtk terakhir
  const falling = (left) => (left > 40 ? strike + 40 : strike + 40 - (40 - left) * 3);
  const held = await run(true, falling);
  assert.equal(held.orders.length, 0);
  assert.match(held.entry.lastDecision, /^sniper: pengaman: /);
  assert.equal(held.asked[0][0], 'BTC');
  const safe = await run(true, () => strike + 200);
  assert.equal(safe.orders.length, 1);
  const off = await run(false, falling);
  assert.equal(off.orders.length, 1);
  assert.equal(off.asked.length, 0);
  // SNIPE_ENABLED=false (mode pantau): syarat & pengaman tetap dihitung, tembakan dicatat tapi tidak dikirim, tanpa probe
  const watch = await run(true, () => strike + 200, { rounds: 2, snipeEnabled: false, snipeProbeEveryRound: true, snipeProbeAtSec: 60, snipeProbeMinProb: 0.5, snipeProbeMaxPrice: 0.99 });
  assert.equal(watch.orders.length, 0);
  assert.match(watch.entry.lastDecision, /mode pantau\): akan menembak UP @ 0\.96/);
  assert.equal(watch.entry.scan.reasons.off, 2); // 2 kali dicek
  assert.equal(watch.entry.scan.fired, false);
  assert.equal(watch.entry.scan.probe, false);
  assert.equal(watch.asked.length, 2); // pengaman tetap diperiksa (2 kali dicek)
  // Tembakan bayangan dicatat SEKALI per market (untuk laporan `bayangan`), walau dicek berulang
  assert.equal(watch.shadow.length, 1);
  assert.deepEqual(
    { strategy: watch.shadow[0].strategy, marketId: watch.shadow[0].marketId, asset: watch.shadow[0].asset, side: watch.shadow[0].side, price: watch.shadow[0].price, live: watch.shadow[0].live },
    { strategy: 'sniper', marketId: 'MKT1', asset: 'BTC', side: 'up', price: 0.96, live: true },
  );
  assert.ok(watch.shadow[0].quantity >= 1);
  // Sniper menyala -> tidak ada catatan bayangan
  assert.equal(safe.shadow.length, 0);
});

test('cek-pengaman: tembakan sniper dari log (termasuk yang tercatat di luar bot) + ringkasan & perbandingan setelan', async () => {
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-cekpeng-'));
  const iso = (ms) => new Date(ms).toISOString();
  const order = (id, side, left, end, extra = {}) => ({ kind: 'order', live: true, ts: iso(end - left * 1000), marketId: id, strategy: 'sniper', side, price: 0.96, prob: 0.999, secondsLeft: left, fast: true, strike: { value: 100 }, ...extra });
  const settle = (id, asset, end, side, outcomeUp, strategy = 'sniper') => ({
    kind: 'settle', v: 3, live: true, ts: iso(end + 30_000), marketId: id, asset, endMs: end, durationSec: 300, outcomeUp, strike: { value: 100 },
    paper: { side, quantity: 30, price: 0.96, fee: 0, strategy },
  });
  const E1 = END;
  const E2 = END + 300_000;
  const E3 = END + 600_000;
  const rows = [
    order('A', 'up', 17, E1), settle('A', 'ETH', E1, 'up', 0), // kalah; harga turun ke batas
    order('B', 'up', 20, E2), settle('B', 'BTC', E2, 'up', 1), // menang; aman
    order('C', 'down', 12, E3), settle('C', 'BTC', E3, 'down', 1, 'manual'), // kalah, tercatat "di luar bot"
    order('D', 'up', 15, E3, { probe: true }), settle('D', 'SOL', E3, 'up', 1), // probe: diabaikan
    order('E', 'up', 15, E3), settle('E', 'CC', E3, 'up', 1), // CC: tidak bisa diuji
  ];
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  const shots = collectSniperShots([{ name: 'Akun1', logDir }], END - 3600_000);
  assert.deepEqual(shots.map((s) => [s.marketId, s.won]), [['A', false], ['B', true], ['E', true], ['C', false]]);
  assert.ok(Math.abs(shots[0].pnl - -28.8) < 1e-9);
  const path0 = {
    ETH: (left) => (left > 30 ? 100.049 : 100.049 - ((30 - left) / 11) * 0.0453), // seperti ETH 12:10
    BTC: (left, end) => (end === E2 ? 100.5 : left > 25 ? 99.9 : 99.9 + (25 - left) * 0.01),
  };
  const prices = {
    binanceSecondPath: async (asset, fromMs, toMs) => {
      if (asset === 'CC') return null;
      const shot = shots.find((s) => s.asset === asset && Math.floor(s.shotMs / 1000) * 1000 === toMs);
      const closes = [];
      for (let t = fromMs; t < toMs; t += 1000) closes.push(path0[asset]((shot.endMs - t) / 1000, shot.endMs));
      return { closes, source: 'tes' };
    },
  };
  await attachPaths(prices, shots);
  assert.equal(shots.find((s) => s.marketId === 'E').skip, 'bukan Binance');
  const sum = summarizeGuard(shots, cfg);
  assert.deepEqual([sum.n, sum.wins, sum.blockedLosses, sum.blockedWins, sum.untested], [3, 1, 2, 0, 1]);
  assert.ok(Math.abs(sum.after - shots[1].pnl) < 1e-9);
  const txt = formatGuardCheck(shots, { hours: 1, setting: cfg, grid: [cfg, { ...cfg, minZ: 3, momentumFrac: 0.9 }] });
  assert.match(txt, /Kekalahan yang DITAHAN pengaman : 2 → rugi dihindari \+\$57\.60/);
  assert.match(txt, /Kemenangan yang ikut DITAHAN    : 0/);
  assert.match(txt, /Akun1 ETH UP @ 0\.96 sisa 17 dtk kilat -\$28\.80 → DITAHAN: harga bergerak/);
  assert.match(txt, /Tidak bisa diuji: 1/);
  assert.match(txt, /MIN_Z=5 {3}FRAC=0\.3 {2}→ {3}\+\$1\.20/);
});
