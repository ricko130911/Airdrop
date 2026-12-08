// Cek akurasi TWAP 60 detik: hitungan bot vs harga resmi Unhedged (priceReferences).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { twapWindows, recomputeTwaps, loggedTwaps, fillOfficial, summarizeTwapCheck, strikesFrom, formatTwapCheck } from '../src/twapcheck.js';
import { Bot } from '../src/bot.js';
import { loadConfig } from '../src/config.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const silent = { info() {}, warn() {}, error() {}, debug() {} };
const iso = (ms) => new Date(ms).toISOString();

/** Market selesai dengan harga awal & akhir resmi. */
function resolved(id, asset, question, endMs, start, end, source = 'binance-1s-klines') {
  const m = structuredClone(fx);
  m.id = id;
  m.question = question;
  m.status = 'RESOLVED';
  m.endTime = iso(endMs);
  const dur = /1 Hour/.test(question) ? 3600_000 : /15 Min/.test(question) ? 900_000 : 300_000;
  const ref = (boundary, price) => ({ asset, source, status: 'final', priceUsd: String(price), windowStart: iso(boundary - 60_000), boundaryAt: iso(boundary) });
  m.priceReferences = { method: 'twap-60s-v1', start: ref(endMs - dur, start), end: ref(endMs, end) };
  m.autoResolution.resolverConfig = { ...m.autoResolution.resolverConfig, asset, venue: source.startsWith('bybit') ? 'bybit' : 'binance', symbol: `${asset}USDT` };
  return m;
}

test('twapWindows: hanya harga resmi yang sudah final', () => {
  const w = twapWindows(fx);
  assert.equal(w.length, 1); // end masih pending
  assert.equal(w[0].kind, 'start');
  assert.equal(w[0].asset, 'BTC');
  assert.ok(Math.abs(w[0].official - 68714.624166666) < 1e-6);
  assert.equal(w[0].boundaryMs - w[0].windowStartMs, 60_000);
});

test('recomputeTwaps + ringkasan: sama persis, selisih, CC dilewati, beda pemenang', async () => {
  const now = Date.UTC(2026, 11, 8, 12, 0);
  const btc = resolved('BTC1', 'BTC', 'BTC Up or Down - 5 Min', now - 600_000, 68000, 68010);
  const eth = resolved('ETH1', 'ETH', 'ETH Up or Down - 5 Min', now - 900_000, 3000, 3000.05);
  const cc = resolved('CC1', 'CC', 'CC Up or Down - 5 Min', now - 600_000, 0.15, 0.151, 'bybit-trades');
  const noRefs = { ...resolved('SOL1', 'SOL', 'SOL Up or Down - 15 Min', now - 1200_000, 140, 139), priceReferences: undefined };
  const full = resolved('SOL1', 'SOL', 'SOL Up or Down - 15 Min', now - 1200_000, 140, 139);
  const sports = { id: 'X', question: 'Lakers vs Celtics', endTime: iso(now - 60_000) };
  const api = {
    feed: async () => ({ items: [btc, eth, cc, noRefs, sports].map((m) => ({ type: 'market', market: m })) }),
    market: async (id) => {
      assert.equal(id, 'SOL1');
      return { market: full };
    },
  };
  // TWAP bot: sama persis kecuali akhir ETH (2999.99 < acuan 3000 → bot DOWN, resmi UP)
  const ours = new Map([
    [`BTC:${now - 600_000 - 300_000}`, 68000],
    [`BTC:${now - 600_000}`, 68010],
    [`ETH:${now - 900_000 - 300_000}`, 3000],
    [`ETH:${now - 900_000}`, 2999.99],
    [`SOL:${now - 1200_000 - 900_000}`, 140],
    [`SOL:${now - 1200_000}`, 139],
  ]);
  const calls = [];
  const prices = {
    setAssetSource() {},
    secondCloses: async (asset, from, to) => {
      calls.push(`${asset}:${to}`);
      const v = ours.get(`${asset}:${to}`);
      return v === undefined ? { sum: 0, count: 0, source: 'none' } : { sum: v * 60, count: 60, source: 'binance-1s' };
    },
  };
  const r = await recomputeTwaps({ api, prices, sinceMs: now - 3 * 3600_000, nowMs: now });
  assert.equal(r.markets, 4); // market non-kripto diabaikan
  assert.equal(calls.some((c) => c.startsWith('CC')), false); // Bybit tidak dihitung ulang
  const sum = summarizeTwapCheck(r.rows);
  assert.deepEqual([sum.byAsset.get('BTC').n, sum.byAsset.get('BTC').exact], [2, 2]);
  assert.equal(sum.byAsset.get('SOL').exact, 2); // detail market diambil karena feed tanpa priceReferences
  assert.equal(sum.byAsset.get('ETH').exact, 1);
  assert.ok(Math.abs(sum.byAsset.get('ETH').max - 0.06 / 3000.05) < 1e-12);
  assert.equal(sum.byAsset.get('CC').skipBybit, 2);
  assert.deepEqual([sum.winners.n, sum.winners.same], [3, 2]);
  assert.equal(sum.winners.diffs[0].asset, 'ETH');
  assert.equal(strikesFrom(r.rows).get('BTC1'), 68000);

  const txt = formatTwapCheck({ hours: 3, recomputed: { ...r, summary: sum }, logged: { rows: [], summary: summarizeTwapCheck([]) } });
  assert.match(txt, /BTC\s+2 harga · sama persis 2\/2 · selisih rata² 0\.00000%/);
  assert.match(txt, /CC\s+tidak bisa dihitung ulang/);
  assert.match(txt, /Pemenang UP\/DOWN sama dengan hasil resmi: 2\/3/);
  assert.match(txt, /beda: .* ETH 5 mnt: resmi UP 3000\.05 vs bot 2999\.99 \(acuan 3000\.00\)/);
  assert.match(txt, /belum ada data: catatan ini mulai terisi/);
  assert.match(txt, /Kesimpulan: ada selisih/);
});

test('loggedTwaps + fillOfficial: TWAP yang dicatat bot (termasuk CC) vs harga resmi', async () => {
  const now = Date.UTC(2026, 11, 8, 12, 0);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-twap-'));
  const rec = (marketId, asset, ours, official, strike) => ({ kind: 'settle', v: 3, marketId, asset, question: `${asset} Up or Down - 5 Min`, endMs: now - 600_000, outcomeUp: 1, strike: strike ? { value: strike } : null, twap60: { ours, count: 60, expected: 60, source: 'bybit-trades', ...(official ? { official } : {}) } });
  const lines = [rec('CC1', 'CC', 0.1512, 0.1512, 0.15), rec('CC2', 'CC', 0.149, null, null), { kind: 'settle', marketId: 'OLD', asset: 'CC', endMs: now - 9 * 3600_000, twap60: { ours: 1, count: 60 } }];
  fs.writeFileSync(path.join(dir, 'decisions.jsonl'), lines.map((l) => JSON.stringify(l)).join('\n') + '\n');
  const rows = loggedTwaps([dir, dir], now - 3 * 3600_000);
  assert.deepEqual(rows.map((r) => r.marketId), ['CC1', 'CC2']);
  const api = { market: async () => ({ market: { priceReferences: { start: { status: 'final', priceUsd: '0.15' }, end: { status: 'final', priceUsd: '0.149' } } } }) };
  await fillOfficial(api, rows);
  assert.deepEqual([rows[1].official, rows[1].strike], [0.149, 0.15]);
  const sum = summarizeTwapCheck(rows);
  assert.deepEqual([sum.byAsset.get('CC').n, sum.byAsset.get('CC').exact], [2, 2]);
  assert.deepEqual([sum.winners.n, sum.winners.same], [2, 2]);
  const empty = { rows: [], markets: 0, summary: summarizeTwapCheck([]) };
  const txt = formatTwapCheck({ hours: 3, recomputed: empty, logged: { rows, summary: sum } });
  assert.match(txt, /CC\s+2 harga · sama persis 2\/2/);
  assert.match(txt, /Kesimpulan: AKURAT/);
});

test('settle: bot mencatat TWAP 60 detik sendiri + harga akhir resmi (twap60)', async () => {
  const m = structuredClone(fx);
  m.id = 'MKT1';
  const endMs = Date.now() + 120_000;
  m.endTime = iso(endMs);
  m.autoResolution.resolverConfig.windowStartTime = iso(endMs - 300_000);
  const api = { feed: async () => ({ items: [{ type: 'market', market: m }] }), market: async () => ({ market: m }) };
  const calls = [];
  const prices = {
    setAssetSource() {},
    series: async () => null,
    twap: async () => null,
    secondCloses: async (a, from, to) => {
      calls.push([a, from, to]);
      return { sum: 68720.5 * 60, count: 60, source: 'binance-1s' };
    },
  };
  const journal = [];
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-twap-bot-'));
  const bot = new Bot({ cfg: { ...loadConfig(), dryRun: true, assets: ['BTC'], logDir }, api, prices, log: { ...silent, journal: (r) => journal.push(r) } });
  await bot.refreshMarkets();
  const entry = bot.markets.get('MKT1');
  entry.lastEval = { pUp: 0.9, at: Date.now() };
  entry.strike = { value: 68714.62, final: true };
  api.market = async () => ({ market: { ...m, status: 'RESOLVED', winningOutcome: entry.sides.up.index, priceReferences: { ...m.priceReferences, end: { ...m.priceReferences.end, status: 'final', priceUsd: '68720.5' } } } });
  assert.equal(await bot.settle(entry), true);
  assert.deepEqual(calls, [['BTC', entry.window.endMs - 60_000, entry.window.endMs]]);
  const rec = journal.find((r) => r.kind === 'settle');
  assert.deepEqual(rec.twap60, { ours: 68720.5, count: 60, expected: 60, source: 'binance-1s', official: 68720.5 });
});
