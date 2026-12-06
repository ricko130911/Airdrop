import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { MarketRecorder, analyzeRecording, formatReport } from '../src/recorder.js';
import { loadConfig } from '../src/config.js';
import { loadRecords } from '../src/analytics.js';

const fx = JSON.parse(fs.readFileSync(new URL('./fixtures/btc-5min.json', import.meta.url)));
const CFG = { snipeMinProb: 0.98, snipeMaxPrice: 0.97, snipeMinPrice: 0.8, snipeMinEv: 0.015, snipeUsd: 30, snipeCheapPrice: 0.93, snipeCheapMinProb: 0.995, feeModel: 'official' };

test('analyzeRecording: tembakan per jendela waktu, transaksi >= 0.90, dan perkiraan order beli menunggu', () => {
  const s = (id, left, pc, up, dn) => ({ k: 's', ts: 1000 - left, id, left, pr: pc, pc, z: 3, ok: true, up, dn, ub: null, db: null });
  const rows = [
    // M1: hasil UP
    s('M1', 120, 0.99, [0.96, 20, 0], null), // jendela 90-180: tembak UP 0.96 -> menang
    s('M1', 70, 0.985, [0.97, 10, 0], null), // jendela 45-90: untung 1.35¢ < 1.5¢ -> tidak menembak
    s('M1', 60, 0.995, [0.97, 10, 0], null), // jendela 45-90: tembak UP 0.97 -> menang
    s('M1', 30, 0.999, null, null), // jendela sekarang: tidak ada penjual
    { k: 't', ts: 900, id: 'M1', left: 150, q: 13, taker: 'ask', legs: [{ o: 'UP', p: 0.97, ahead: 40 }], pr: 0.99, pc: 0.995 },
    { k: 't', ts: 950, id: 'M1', left: 20, q: 5, taker: 'bid', legs: [{ o: 'DOWN', p: 0.02 }, { o: 'UP', p: 0.98 }], pr: 1, pc: 1 },
    // M2: hasil DOWN
    s('M2', 100, 0.99, [0.95, 30, 0], null), // jendela 90-180: tembak UP -> kalah
    s('M2', 110, 0.99, [0.9, 30, 0], null), // ask murah < 0.93 dan yakin < 99.5%: ditahan (dicek lebih dulu karena urut waktu)
    // M3: tidak ada hasil -> diabaikan
    s('M3', 100, 0.99, [0.96, 30, 0], null),
  ];
  const outcomes = new Map([['M1', 1], ['M2', 0]]);
  const r = analyzeRecording(rows, outcomes, CFG);
  assert.equal(r.markets, 2);
  const [now, mid, early] = r.taker;
  assert.equal(now.shots, 0);
  assert.equal(mid.shots, 1);
  assert.equal(mid.wins, 1);
  assert.equal(early.shots, 2);
  assert.equal(early.wins, 1);
  assert.ok(early.pnl < 0); // satu menang kecil, satu kalah besar
  const b150 = r.tradeBuckets.find((b) => b.key === '90-180 dtk');
  assert.equal(b150.winQty, 13);
  const bNow = r.tradeBuckets.find((b) => b.key.startsWith('4-45'));
  assert.equal(bNow.winQty, 5); // leg UP 0.98 (pemenang)
  assert.equal(r.maker.n, 1);
  assert.equal(r.maker.wins, 1);
  assert.equal(r.maker.ahead, 40);
  assert.match(formatReport(r), /90-180 dtk\s+2\s+2\s+50\.0%/);
});

test('MarketRecorder: mencatat sampel (dengan keyakinan model) dan transaksi dari gateway', async () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-rec-'));
  const file = path.join(d, 'rekaman.jsonl');
  const endMs = Date.now() + 60_000;
  const m = structuredClone(fx);
  m.id = 'MKT1';
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  const api = { feed: async () => ({ items: [{ type: 'market', market: m }] }) };
  const bot = { computeProbability: async () => ({ pUp: 0.99, zUp: 3.1, dataOk: true }), learner: { calibrate: (p) => p } };

  class FakeWS {
    constructor() {
      this.readyState = 0;
      setTimeout(() => {
        this.readyState = 1;
        this.onopen?.();
      }, 5);
    }
    send(s) {
      const msg = JSON.parse(s);
      const reply = (obj, ms = 5) => setTimeout(() => this.onmessage?.({ data: JSON.stringify(obj) }), ms);
      if (msg.method === 'snapshot') reply({ id: msg.id, result: { cur_event_id: 1, orderbooks: [{ outcome: 'out_0', asks: [{ price: 0.96, quantity: '20.00' }], bids: [{ price: 0.95, quantity: '7.00' }] }, { outcome: 'out_1', asks: [], bids: [] }] } });
      if (msg.method === 'subscribe') reply({ msg: 'trade', market_id: 'MKT1', quantity: '13.00', taker_side: 'ask', legs: [{ outcome: 'out_0', price: 0.95 }] }, 60);
    }
    close() {}
  }
  const rec = new MarketRecorder({ api, cfg: { ...loadConfig(), assets: ['BTC'] }, bot, prices: null, log: null, file, WebSocketImpl: FakeWS, url: 'wss://test', sampleMs: 40 });
  const counts = await rec.run(400);
  const rows = loadRecords(file);
  const sRow = rows.find((r) => r.k === 's' && r.up);
  const tRow = rows.find((r) => r.k === 't');
  assert.ok(counts.samples >= 2);
  assert.equal(counts.trades, 1);
  assert.deepEqual(sRow.up, [0.96, 20, 0]);
  assert.equal(sRow.pr, 0.99);
  assert.equal(sRow.a, 'BTC');
  assert.deepEqual(tRow.legs, [{ o: 'UP', p: 0.95, ahead: 7 }]);
  assert.equal(tRow.taker, 'ask');
  assert.equal(tRow.pr, 0.99);
});

test('analyzeRecording bagian 4-5: sebaran semua transaksi & uji strategi pada transaksi nyata', () => {
  const t = (id, ts, left, q, legs, pr = null, pc = null) => ({ k: 't', ts, id, left, q, taker: 'bid', legs, pr, pc });
  const rows = [
    // M1: hasil UP
    t('M1', 1, 200, 10, [{ o: 'UP', p: 0.8 }], 0.97, 0.96), // > 3 menit, favorit UP 0.80 (menang)
    t('M1', 2, 30, 5, [{ o: 'DOWN', p: 0.04 }, { o: 'UP', p: 0.96 }], 0.995, 0.99), // 4-45 dtk, UP 0.96
    // M2: hasil DOWN
    t('M2', 3, 100, 20, [{ o: 'UP', p: 0.95 }], 0.99, 0.985), // 90-180 dtk: favorit UP kalah
    t('M2', 4, 2, 3, [{ o: 'DOWN', p: 0.99 }]), // < 4 dtk
    t('M2', 5, 50, 4, [{ o: 'UP', p: 0.6 }]), // tanpa keyakinan model
  ];
  const r = analyzeRecording(rows, new Map([['M1', 1], ['M2', 0]]), { ...CFG, snipeMinPrice: 0.93, snipeMaxSec: 45 });
  assert.equal(r.trades.total, 5);
  assert.equal(r.trades.withModel, 3);
  const cell = (key, i) => r.trades.dist.find((d) => d.key === key).cells[i];
  assert.deepEqual(cell('> 3 menit', 1), { n: 1, favWins: 1 });
  assert.deepEqual(cell('90-180 dtk', 3), { n: 1, favWins: 0 });
  assert.deepEqual(cell('4-45 dtk', 3), { n: 1, favWins: 1 });
  assert.deepEqual(cell('45-90 dtk', 0), { n: 1, favWins: 0 });
  assert.deepEqual(cell('< 4 dtk', 4), { n: 1, favWins: 1 });

  const [now, early, , mid, , edge] = r.trades.strategies;
  const cost = (q, p) => q * (p + 0.05 * p * (1 - p));
  assert.deepEqual([now.shots, now.wins], [1, 1]);
  assert.ok(Math.abs(now.pnl - (5 - cost(5, 0.96))) < 1e-9); // dibatasi 5 kontrak yang ditransaksikan
  assert.deepEqual([early.shots, early.wins], [2, 1]);
  assert.ok(Math.abs(early.pnl - (5 - cost(5, 0.96) - cost(10, 0.95))) < 1e-9); // M2: kalah 10 kontrak ($10)
  assert.deepEqual([mid.shots, mid.wins], [1, 1]);
  assert.ok(Math.abs(mid.pnl - (10 - cost(10, 0.8))) < 1e-9);
  assert.equal(edge.shots, 1); // M2 UP 0.95: untung model hanya ~3 sen

  const text = formatReport(r);
  assert.match(text, /== 4\. SEMUA transaksi nyata/);
  assert.match(text, /> 3 menit\s+-\s+1 \(100%\)/);
  assert.match(text, /Yakin>=0\.95, harga 0\.70-0\.85\s+1\s+100\.0%\s+\+\$1\.92/);
});

test('MarketRecorder: transaksi di luar jendela sampel tetap dicatat dengan keyakinan model saat itu', async () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-rec2-'));
  const file = path.join(d, 'rekaman.jsonl');
  const endMs = Date.now() + 240_000; // sisa 4 menit: di luar jendela sampel 3 menit
  const m = structuredClone(fx);
  m.id = 'MKT2';
  m.endTime = new Date(endMs).toISOString();
  m.autoResolution.resolverConfig.windowStartTime = new Date(endMs - 300_000).toISOString();
  const api = { feed: async () => ({ items: [{ type: 'market', market: m }] }) };
  const seen = [];
  const bot = { computeProbability: async (_e, left) => (seen.push(left), { pUp: 0.2, zUp: -1, dataOk: true }), learner: { calibrate: (p) => p } };
  class FakeWS {
    constructor() {
      this.readyState = 0;
      setTimeout(() => {
        this.readyState = 1;
        this.onopen?.();
      }, 5);
    }
    send(s) {
      const msg = JSON.parse(s);
      const reply = (obj, ms = 5) => setTimeout(() => this.onmessage?.({ data: JSON.stringify(obj) }), ms);
      if (msg.method === 'snapshot') reply({ id: msg.id, result: { cur_event_id: 1, orderbooks: [] } });
      if (msg.method === 'subscribe') reply({ msg: 'trade', market_id: 'MKT2', quantity: '4.00', taker_side: 'bid', legs: [{ outcome: 'out_1', price: 0.78 }] }, 30);
    }
    close() {}
  }
  const rec = new MarketRecorder({ api, cfg: { ...loadConfig(), assets: ['BTC'] }, bot, prices: null, log: null, file, WebSocketImpl: FakeWS, url: 'wss://test', sampleMs: 40 });
  await rec.run(400); // antrean kirim gateway dikirim tiap 150 ms
  const rows = loadRecords(file);
  assert.equal(rows.filter((r) => r.k === 's').length, 0); // tidak ada sampel (di luar 3 menit terakhir)
  const tRow = rows.find((r) => r.k === 't');
  assert.deepEqual(tRow.legs, [{ o: 'DOWN', p: 0.78, ahead: null }]); // book kosong: antrean tidak diketahui
  assert.equal(tRow.pr, 0.2);
  assert.equal(tRow.z, -1);
  assert.ok(seen[0] > 180 && seen[0] <= 240);
});

test('analyzeRecording: setelan mode pembuka ikut diuji, termasuk per aset', () => {
  const t = (id, a, ts, left, legs, pr, pc) => ({ k: 't', ts, id, a, left, q: 10, taker: 'bid', legs, pr, pc });
  const rows = [
    t('M1', 'CC', 1, 200, [{ o: 'UP', p: 0.8 }], 0.9, 0.95), // pembuka: yakin 0.90 vs 0.80 -> beli, menang
    t('M2', 'SOL', 2, 220, [{ o: 'UP', p: 0.83 }], 0.92, 0.97), // beli, kalah
    t('M3', 'BTC', 3, 300, [{ o: 'UP', p: 0.8 }], 0.95, 0.95), // > OPENER_MAX_SEC 240: tidak dibeli oleh setelan sekarang
  ];
  const cfg = { ...CFG, snipeMinPrice: 0.93, snipeMaxSec: 45, openerMinProb: 0.85, openerMinPrice: 0.5, openerMaxPrice: 0.92, openerMinEdge: 0.06, openerMaxSec: 240 };
  const r = analyzeRecording(rows, new Map([['M1', 1], ['M2', 0], ['M3', 1]]), cfg);
  const op = r.trades.strategies.find((s) => s.opener);
  assert.deepEqual([op.shots, op.wins], [2, 1]);
  assert.deepEqual(Object.keys(op.byAsset).sort(), ['CC', 'SOL']);
  const early = r.trades.strategies.find((s) => s.key === 'Pembuka, sejak awal round');
  assert.equal(early.shots, 3);
  assert.match(formatReport(r), /Pembuka sekarang per aset: CC 1\/1 menang/);
});
