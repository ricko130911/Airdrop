// Laporan riwayat: hasil per minggu & strategi + rincian sniper.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { collectHistory, summarizeHistory, formatHistory, weekStartMs, stats } from '../src/sniperhistory.js';

const iso = (ms) => new Date(ms).toISOString();
const settle = (id, end, { side = 'up', outcomeUp = 1, price = 0.9, quantity = 10, strategy = 'sniper', left = 20, probe = false, asset = 'BTC' } = {}) => ({
  kind: 'settle', v: 3, live: true, ts: iso(end + 30_000), marketId: id, asset, endMs: end, durationSec: 300, outcomeUp, strike: { value: 100 },
  paper: { side, quantity, price, fee: 0, strategy, probe, fill: { secondsLeft: left } },
});

test('weekStartMs: Senin 00:00 WIB', () => {
  // Kamis 10/12/2026 12:00 WIB -> Senin 07/12/2026 00:00 WIB = 06/12 17:00 UTC
  assert.equal(weekStartMs(Date.UTC(2026, 11, 10, 5)), Date.UTC(2026, 11, 6, 17));
  // Senin 07/12 00:30 WIB masih minggu yang sama; Minggu 06/12 23:30 WIB minggu sebelumnya
  assert.equal(weekStartMs(Date.UTC(2026, 11, 6, 17, 30)), Date.UTC(2026, 11, 6, 17));
  assert.equal(weekStartMs(Date.UTC(2026, 11, 6, 16, 30)), Date.UTC(2026, 10, 29, 17));
});

test('stats: impas, rata-rata menang/kalah, 1 kalah menghapus berapa menang', () => {
  const t = (won, price, q) => ({ won, price, quantity: q, cost: price * q, pnl: won ? q - price * q : -price * q });
  const s = stats([t(true, 0.96, 30), t(true, 0.96, 30), t(false, 0.96, 30)]);
  assert.equal(s.n, 3);
  assert.equal(s.wins, 2);
  assert.ok(Math.abs(s.breakeven - 0.96) < 1e-9);
  assert.ok(Math.abs(s.avgWin - 1.2) < 1e-9);
  assert.ok(Math.abs(s.avgLoss + 28.8) < 1e-9);
  assert.ok(Math.abs(s.winsPerLoss - 24) < 1e-9);
  assert.ok(Math.abs(s.pnl + 26.4) < 1e-9);
});

test('riwayat: per minggu & strategi, posisi "di luar bot" dengan order sniper dihitung sniper, probe diabaikan', () => {
  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-riwayat-'));
  const W1 = Date.UTC(2026, 10, 17, 5); // Selasa 17/11 12:00 WIB
  const W2 = Date.UTC(2026, 11, 9, 5); // Rabu 09/12 12:00 WIB
  const rows = [
    { kind: 'order', live: true, ts: iso(W1 - 20_000), marketId: 'a', strategy: 'sniper', side: 'up', price: 0.85 },
    settle('a', W1, { price: 0.85, quantity: 10 }), // sniper menang +1.5
    settle('b', W1 + 300_000, { price: 0.88, quantity: 10, left: 35 }), // sniper menang +1.2
    settle('c', W1 + 600_000, { price: 0.5, quantity: 4, strategy: 'opener' }), // pembuka menang +2
    settle('p', W1 + 900_000, { price: 0.97, quantity: 1, probe: true }), // probe
    { kind: 'order', live: true, ts: iso(W2 - 12_000), marketId: 'd', strategy: 'sniper', side: 'down', price: 0.97, fast: true },
    settle('d', W2, { side: 'down', outcomeUp: 1, price: 0.97, quantity: 30, strategy: 'manual', left: 12 }), // sniper kalah -29.1
    settle('e', W2 + 300_000, { price: 0.96, quantity: 5, left: 15, asset: 'ETH' }), // sniper menang +0.2
    settle('f', W2 + 600_000, { side: 'up', outcomeUp: 0, price: 0.6, quantity: 2, strategy: 'manual' }), // di luar bot, tanpa order sniper
  ];
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  const trades = collectHistory([{ name: 'Akun1', logDir }]);
  assert.equal(trades.length, 6);
  assert.equal(trades.find((t) => t.side === 'down').strategy, 'sniper');
  assert.equal(trades.filter((t) => t.strategy === 'manual').length, 1);
  assert.equal(trades.find((t) => t.side === 'down').fast, true);
  assert.equal(trades.find((t) => t.price === 0.85).fast, false);
  assert.equal(trades.find((t) => t.price === 0.88).fast, null); // tanpa order tercatat

  const h = summarizeHistory(trades, { nowMs: W2 + 3600_000, days: 3 });
  assert.equal(h.weeks.length, 2);
  assert.equal(h.weeks[0].by.sniper.n, 2);
  assert.ok(Math.abs(h.weeks[0].by.sniper.pnl - 2.7) < 1e-9);
  assert.ok(Math.abs(h.weeks[1].by.sniper.pnl - (0.2 - 29.1)) < 1e-9);
  assert.equal(h.sniper.n, 4);
  assert.deepEqual(h.byPrice.map((r) => [r.label, r.n]), [['0.85-0.90', 2], ['0.95-0.97', 1], ['>= 0.97', 1]]);
  assert.deepEqual(h.byStake.map((r) => [r.label, r.n]), [['<= $5', 1], ['$5-10', 2], ['$20-30', 1]]);
  assert.deepEqual(h.byLeft.map((r) => [r.label, r.n]), [['11-20 dtk', 3], ['31-45 dtk', 1]]);
  assert.equal(h.daily.length, 1); // hanya 09/12 di 3 hari terakhir
  assert.deepEqual(h.byMode.map((r) => [r.label, r.n, r.wins]), [['kilat ⚡', 1, 0], ['biasa', 1, 1], ['tak tercatat', 2, 2]]);

  const out = formatHistory(h);
  assert.match(out, /TOTAL PER STRATEGI/);
  assert.match(out, /16\/11-22\/11 +total +\+\$4\.70 · sniper 2x \+\$2\.70 · pembuka 1x \+\$2\.00/);
  assert.match(out, /SNIPER PER HARGA BELI/);
  assert.match(out, /kilat ⚡ +1 posisi · menang +0\.0%/);
  assert.match(out, /di luar bot/);
  assert.match(out, /1 kekalahan menghapus/);
});

test('riwayat: tanpa posisi', () => {
  const out = formatHistory(summarizeHistory([], { nowMs: Date.now() }));
  assert.match(out, /Belum ada posisi/);
});

test('riwayat: golongan round sniper (tembak, ada posisi, tak dievaluasi, tak yakin, tanpa penjual, mahal, ditahan)', async () => {
  const { roundCategory, collectRoundCauses, formatRoundCauses } = await import('../src/sniperhistory.js');
  const scan = (x) => ({ ticks: 10, maxProb: 0.99, bestEligible: null, reasons: {}, fired: false, ...x });
  assert.deepEqual(roundCategory({ scan: scan({ fired: true }) }), { cat: 'fired' });
  assert.deepEqual(roundCategory({ scan: null, paper: { strategy: 'sniper' } }), { cat: 'fired' });
  assert.deepEqual(roundCategory({ scan: null, paper: { strategy: 'manual' } }), { cat: 'held' });
  assert.deepEqual(roundCategory({ scan: { ticks: 0 }, paper: null }), { cat: 'idle' });
  assert.deepEqual(roundCategory({ scan: scan({ maxProb: 0.9, reasons: { unsure: 10 } }) }), { cat: 'unsure' });
  assert.deepEqual(roundCategory({ scan: scan({ reasons: { no_ask: 10 } }) }), { cat: 'noSeller' });
  assert.deepEqual(roundCategory({ scan: scan({ bestEligible: { ask: 0.99, prob: 0.995 } }) }), { cat: 'pricey' });
  assert.deepEqual(
    roundCategory({ scan: scan({ bestEligible: { ask: 0.96, prob: 0.995 }, reasons: { unsure: 9, thin_ev: 2, fresh_move: 3 } }) }),
    { cat: 'blocked', reason: 'fresh_move' },
  );
  assert.deepEqual(
    roundCategory({ scan: scan({ bestEligible: { ask: 0.96, prob: 0.995 }, reasons: { fresh_move: 5, off: 1 } }) }),
    { cat: 'blocked', reason: 'off' },
  );

  const logDir = fs.mkdtempSync(path.join(os.tmpdir(), 'unh-sebab-'));
  const D = Date.UTC(2026, 11, 1, 5);
  const rec = (i, x) => ({ kind: 'settle', v: 3, live: true, ts: iso(D + i * 300_000), marketId: `m${i}`, endMs: D + i * 300_000, outcomeUp: 1, ...x });
  const rows = [
    rec(0, { scan: scan({ fired: true }), paper: { side: 'up', quantity: 10, price: 0.97, strategy: 'sniper' } }),
    rec(1, { scan: scan({ bestEligible: { ask: 0.99, prob: 0.995 } }) }),
    rec(2, { scan: scan({ bestEligible: { ask: 0.95, prob: 0.995 }, reasons: { thin_ev: 4 } }) }),
    rec(3, { scan: null, paper: null }),
    { ...rec(4, {}), live: false }, // simulasi: diabaikan
  ];
  fs.writeFileSync(path.join(logDir, 'decisions.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
  const out = collectRoundCauses([{ name: 'Akun1', logDir }], D - 3600_000);
  assert.equal(out.length, 1);
  assert.equal(out[0].n, 4);
  assert.deepEqual(out[0].cats, { fired: 1, pricey: 1, blocked: 1, idle: 1 });
  const txt = formatRoundCauses(out);
  assert.match(txt, /KENAPA SNIPER/);
  assert.match(txt, /01\/12 +4 +1 +0 +1 +0 +0 +1 +1  untung tipis setelah fee 1/);
});
