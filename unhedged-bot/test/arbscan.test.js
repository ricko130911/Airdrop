// Pemindai arbitrase UP + DOWN (hanya membaca).
import test from 'node:test';
import assert from 'node:assert/strict';
import { completeSets, ArbScanner, summarizeArb, formatArb } from '../src/arbscan.js';
import { MarketBook } from '../src/gateway.js';
import { LiveBook } from '../src/livebook.js';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fee = (p) => 0.05 * p * (1 - p);

test('completeSets: jalan menuruni kedua tangga harga, total harus di BAWAH batas, fee resmi per kaki', () => {
  const up = [
    { price: 0.45, qty: 5 },
    { price: 0.47, qty: 10 },
  ];
  const down = [
    { price: 0.48, qty: 3 },
    { price: 0.5, qty: 20 },
  ];
  const r = completeSets(up, down, { maxSum: 0.96, feeRate: 0.05, feeModel: 'official' });
  // 3 set @ 0.45+0.48=0.93, 2 set @ 0.45+0.50=0.95, lalu 0.47+0.50=0.97 (berhenti)
  assert.equal(r.sets, 5);
  assert.equal(r.bestSum, 0.93);
  assert.ok(Math.abs(r.cost - (3 * 0.93 + 2 * 0.95)) < 1e-9);
  const f = 3 * (fee(0.45) + fee(0.48)) + 2 * (fee(0.45) + fee(0.5));
  assert.ok(Math.abs(r.profit - (5 - r.cost - f)) < 1e-9);
  // Tepat 0.96 bukan "di bawah 0.96"
  assert.equal(completeSets([{ price: 0.46, qty: 9 }], [{ price: 0.5, qty: 9 }], { maxSum: 0.96 }).sets, 0);
  // Pasar normal di akhir round: UP 0.97 + DOWN 0.04 = 1.01
  const n = completeSets([{ price: 0.97, qty: 9 }], [{ price: 0.04, qty: 9 }], { maxSum: 0.96 });
  assert.deepEqual([n.sets, n.bestSum], [0, 1.01]);
  // Satu sisi kosong
  assert.equal(completeSets([], [{ price: 0.1, qty: 9 }]).bestSum, null);
});

test('MarketBook.buyLadder: ask langsung + beli lewat order beli sisi lawan (1 - bid)', () => {
  const b = new MarketBook();
  b.loadSnapshot({
    cur_event_id: 1,
    orderbooks: [
      { outcome: 'out_0', asks: [{ price: 0.6, quantity: '5' }], bids: [{ price: 0.3, quantity: '2' }] },
      { outcome: 'out_1', asks: [{ price: 0.72, quantity: '1' }], bids: [{ price: 0.45, quantity: '4' }] },
    ],
  });
  assert.deepEqual(b.buyLadder('out_0', 'out_1'), [
    { price: 0.55, qty: 4, cross: true },
    { price: 0.6, qty: 5, cross: false },
  ]);
  assert.deepEqual(b.buyLadder('out_1', 'out_0'), [
    { price: 0.7, qty: 2, cross: true },
    { price: 0.72, qty: 1, cross: false },
  ]);
});

/** Gateway palsu minimal (sama seperti di livebook.test.js). */
function fakeGateway() {
  const gw = { sockets: [], sent: [], books: new Map() };
  gw.WS = class FakeWS {
    constructor() {
      this.readyState = 0;
      gw.sockets.push(this);
      setTimeout(() => {
        this.readyState = 1;
        this.onopen?.();
      }, 1);
    }
    send(s) {
      const msg = JSON.parse(s);
      gw.sent.push(msg);
      const id = msg.params?.market_id;
      if (msg.method === 'subscribe') this.push({ id: msg.id, result: { subscribed: true } });
      if (msg.method === 'snapshot') this.push({ id: msg.id, result: { cur_event_id: 10, orderbooks: gw.books.get(id) ?? [] } });
    }
    push(obj) {
      this.onmessage?.({ data: JSON.stringify(obj) });
    }
    close() {
      this.readyState = 3;
      setTimeout(() => this.onclose?.({ code: 1000 }), 0);
    }
  };
  return gw;
}

test('ArbScanner: peluang dicatat (mulai, dikonfirmasi snapshot ulang, selesai), market selesai, ringkasan', async () => {
  const gw = fakeGateway();
  gw.books.set('M1', [
    { outcome: 'out_0', asks: [{ price: 0.97, quantity: '10' }], bids: [] },
    { outcome: 'out_1', asks: [{ price: 0.04, quantity: '10' }], bids: [] },
  ]);
  let t = Date.parse('2026-12-08T07:00:00Z');
  const out = [];
  const scanner = new ArbScanner({ api: null, cfg: { feeModel: 'official' }, maxSum: 0.96, out: (s) => out.push(s), now: () => t });
  scanner.liveBook = new LiveBook({ WebSocketImpl: gw.WS, url: 'wss://test', sendGapMs: 2, housekeepMs: 20, onChange: (id, kind) => scanner.check(id, kind) });
  const endMs = t + 120_000;
  scanner.add({ market: { id: 'M1', feeSchedule: [{ tier: 0, takerFeeRate: '0.05' }] }, asset: 'BTC', durationSec: 300, window: { startMs: endMs - 300_000, endMs } });
  scanner.liveBook.start();
  await sleep(40);
  assert.ok(scanner.liveBook.isReady('M1'));
  assert.equal(scanner.markets.get('M1').minSum, 1.01);
  assert.equal(out.length, 0);

  // Penjual DOWN murah muncul: UP 0.90 x 4 + DOWN 0.04 x 10 = 0.94 < 0.96
  t += 1000;
  gw.sockets.at(-1).push({ msg: 'snapshot_update', event_id: 11, market_id: 'M1', updates: [{ price: 0.9, quantity: '4', side: 'ask', outcome: 'out_0' }] });
  assert.match(out[0], /PELUANG BTC 5 mnt sisa 119 dtk: UP 0\.90 \+ DOWN 0\.04 = 0\.94 → 4 set/);
  const snaps = gw.sent.filter((m) => m.method === 'snapshot').length;
  assert.equal(snaps, 1); // snapshot ulang diminta (dikirim di antrean berikutnya)
  gw.books.set('M1', [
    { outcome: 'out_0', asks: [{ price: 0.9, quantity: '4' }, { price: 0.97, quantity: '10' }], bids: [] },
    { outcome: 'out_1', asks: [{ price: 0.04, quantity: '10' }], bids: [] },
  ]);
  await sleep(20); // snapshot ulang tiba: peluang masih ada -> terkonfirmasi
  assert.equal(scanner.markets.get('M1').episode.confirmed, true);

  // Diambil orang lain 1.5 dtk kemudian
  t += 1500;
  gw.sockets.at(-1).push({ msg: 'snapshot_update', event_id: 99, market_id: 'M1', updates: [{ price: 0.9, quantity: '0', side: 'ask', outcome: 'out_0' }] });
  scanner.housekeep();
  assert.ok(scanner.markets.get('M1').episode); // belum ditutup (tunggu 2 dtk, bisa muncul lagi)
  t += 2500;
  scanner.housekeep();
  assert.equal(scanner.markets.get('M1').episode, null);
  const ep = scanner.rows.find((r) => r.kind === 'arb-episode');
  assert.equal(ep.durationMs, 1500);
  assert.equal(ep.maxSets, 4);
  assert.equal(ep.bestSum, 0.94);
  assert.ok(Math.abs(ep.maxProfit - (4 - 4 * 0.94 - 4 * (fee(0.9) + fee(0.04)))) < 1e-9);

  // Market selesai
  t = endMs + 6000;
  scanner.housekeep();
  assert.equal(scanner.markets.size, 0);
  const mk = scanner.rows.find((r) => r.kind === 'arb-market');
  assert.deepEqual([mk.minSum, mk.episodes, mk.seen], [0.94, 1, true]);
  scanner.liveBook.stop();

  const s = summarizeArb([{ kind: 'arb-start', at: endMs - 600_000, ts: new Date(endMs - 600_000).toISOString() }, ...scanner.rows], { maxSum: 0.96 });
  assert.equal(s.episodes.length, 1);
  assert.equal(s.confirmed, 1);
  assert.equal(s.buckets.below, 1);
  const txt = formatArb(s);
  assert.match(txt, /HASIL: ADA 1 peluang di 1 market/);
  assert.match(txt, /UP 0\.90 \+ DOWN 0\.04 = 0\.94  maks 4 set/);
});

test('summarizeArb/formatArb: tanpa peluang -> TIDAK ADA, sebaran total harga terendah per market', () => {
  const at = Date.parse('2026-12-08T07:00:00Z');
  const ts = (ms) => new Date(ms).toISOString();
  const rows = [
    { kind: 'arb-start', at, maxSum: 0.96, ts: ts(at) },
    { kind: 'arb-market', name: 'BTC 5 mnt', endMs: at + 300_000, seen: true, minSum: 1.0, minSumLeft: 3, ts: ts(at + 305_000) },
    { kind: 'arb-market', name: 'ETH 5 mnt', endMs: at + 300_000, seen: true, minSum: 0.98, minSumLeft: 1, ts: ts(at + 305_000) },
    { kind: 'arb-market', name: 'CC 1 jam', endMs: at + 3600_000, seen: true, minSum: 1.04, minSumLeft: 900, ts: ts(at + 3605_000) },
    { kind: 'arb-market', name: 'SOL 5 mnt', endMs: at + 3600_000, seen: false, minSum: null, ts: ts(at + 3605_000) },
    { kind: 'arb-stop', at: at + 7200_000, ts: ts(at + 7200_000) },
  ];
  const s = summarizeArb(rows);
  assert.equal(Math.round(s.hours * 10) / 10, 2);
  assert.deepEqual(s.buckets, { below: 0, near: 1, one: 1, above: 1, empty: 1 });
  const txt = formatArb(s);
  assert.match(txt, /HASIL: TIDAK ADA peluang di bawah \$0\.96/);
  assert.match(txt, /terendah: 0\.98 · ETH 5 mnt/);
});
